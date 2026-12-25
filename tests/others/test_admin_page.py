"""Web 管理页（admin_page/ 包）的行为测试。

覆盖：鉴权三态（401/403/429）与双 header 形态、meta 内容、实时群列表采集
（mock uninfo interface，群键口径与 get_group_key 一致）、群级开关写入、
全局通配开关、运行时配置覆盖（校验/落盘/回落）、黑名单管理、群键校验、
平台名白名单。

路由挂独立 FastAPI app（不依赖 driver 配置），fastapi 由 dev 依赖提供；
全局态（platform_switch / slides / blacklist / grants）全部 monkeypatch 隔离，
不落真实数据目录。
"""

import enum
from typing import Any

import pytest

AUTH = {"Authorization": "Bearer admin-token-123"}


# ── 全局态隔离夹具 ──────────────────────────────────────────────────


@pytest.fixture(autouse=True)
async def admin_env(tmp_path, monkeypatch):
    """独立 token / 数据目录 / 限流桶 / 全局态，不落真实目录。"""
    from nonebot_plugin_parser.config import pconfig

    monkeypatch.setattr(pconfig, "parser_admin_page_token", "admin-token-123")
    # overrides 落盘跟随 data_dir：指向 tmp_path，测试互不污染
    monkeypatch.setattr("nonebot_plugin_parser.config._data_dir", tmp_path)

    # 全局态：进程级单例 dict/set，直接替换 + 写盘 no-op
    import nonebot_plugin_parser.platform_switch as ps_mod
    import nonebot_plugin_parser.douyin_slides_switch as slides_mod
    from nonebot_plugin_parser.matchers import auth
    from nonebot_plugin_parser.admin_page import groups as groups_mod

    monkeypatch.setattr(ps_mod, "_DISABLED_PLATFORMS_DICT", {})
    monkeypatch.setattr(ps_mod, "save_disabled_platforms", lambda: None)
    monkeypatch.setattr(slides_mod, "_LEGACY_GROUPS", set())
    monkeypatch.setattr(slides_mod, "save_legacy_groups", lambda: None)
    monkeypatch.setattr(groups_mod, "_cache", None)  # 群列表 TTL 缓存逐用例清空
    monkeypatch.setattr(groups_mod, "_member_cache", {})  # 群成员 TTL 缓存同上
    monkeypatch.setattr(auth, "_BLACKLIST", set())
    monkeypatch.setattr(auth, "_save_blacklist", lambda: None)
    monkeypatch.setattr(auth, "_GRANTS", {"global": {}, "groups": {}})
    monkeypatch.setattr(auth, "_save_grants", lambda: None)

    from nonebot_plugin_parser.admin_page import routes

    routes._rate_buckets.clear()
    yield
    routes._rate_buckets.clear()


@pytest.fixture
async def client(admin_env):
    from httpx import AsyncClient, ASGITransport
    from fastapi import FastAPI

    from nonebot_plugin_parser.admin_page.routes import build_router

    app = FastAPI()
    app.include_router(build_router())
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://admin.test") as ac:
        yield ac


# ── 鉴权 ────────────────────────────────────────────────────────────


async def test_auth_missing_token_401(client):
    assert (await client.get("/parser/admin/api/meta")).status_code == 401


async def test_auth_wrong_token_403(client):
    r = await client.get("/parser/admin/api/meta", headers={"Authorization": "Bearer wrong"})
    assert r.status_code == 403


async def test_auth_x_admin_token_header(client):
    r = await client.get("/parser/admin/api/meta", headers={"X-Admin-Token": "admin-token-123"})
    assert r.status_code == 200


async def test_auth_rate_limited_429(client):
    for _ in range(10):
        await client.get("/parser/admin/api/meta", headers={"Authorization": "Bearer wrong"})
    r = await client.get("/parser/admin/api/meta", headers=AUTH)
    assert r.status_code == 429
    assert "Retry-After" in r.headers


async def test_admin_page_html_no_auth(client):
    """静态壳不含数据也不鉴权，可直接取；frame/缓存防护头在位。"""
    r = await client.get("/parser/admin")
    assert r.status_code == 200
    assert "Parser 管理页" in r.text
    assert "no-store" in r.headers.get("cache-control", "")
    assert r.headers.get("x-frame-options") == "DENY"
    assert "frame-ancestors 'none'" in r.headers.get("content-security-policy", "")


async def test_auth_precedes_body_parse(client):
    """鉴权先于 body 解析：无 token 时即便 body 畸形/超大也必须 401，
    不给未鉴权方任何免鉴权的解析/缓冲服务（前置认证 DoS 修复的钉子）。"""
    r = await client.put(
        "/parser/admin/api/config",
        headers={"Content-Type": "application/json"},
        content=b'{"broken json...' + b"A" * 4096,
    )
    assert r.status_code == 401


async def test_body_size_limit_413(client):
    """合法 token 但 body 超 64KB 上限 → 413，不进入处理逻辑。"""
    r = await client.put(
        "/parser/admin/api/config",
        headers={**AUTH, "Content-Type": "application/json"},
        content=b'{"parser_max_size": 50, "pad": "' + b"A" * 70000 + b'"}',
    )
    assert r.status_code == 413


async def test_api_responses_no_store(client):
    """数据端点响应必须 no-store（黑名单/授权/群列表不得进任何缓存层）。"""
    for path in ("api/meta", "api/groups"):
        r = await client.get(f"/parser/admin/{path}", headers=AUTH)
        assert r.status_code == 200
        assert r.headers.get("cache-control") == "no-store"


async def test_blacklist_whitespace_user_id_422(client):
    r = await client.put("/parser/admin/api/blacklist", headers=AUTH, json={"user_id": "   ", "action": "add"})
    assert r.status_code == 422


async def test_tdl_ns_charset_rejected(client, monkeypatch):
    """tdl_ns 会进子进程 argv 与 Path 拼接：路径分隔符/前置 -/. 必须拒。"""
    from nonebot_plugin_parser.config import pconfig

    monkeypatch.setattr(pconfig, "parser_tdl_ns", "default")
    for bad in ("../evil", "a/b", "a\\b", ".", "..", "-login"):
        r = await client.put("/parser/admin/api/config", headers=AUTH, json={"parser_tdl_ns": bad})
        assert r.status_code == 422, bad
    assert pconfig.parser_tdl_ns == "default"
    r = await client.put("/parser/admin/api/config", headers=AUTH, json={"parser_tdl_ns": "tdl-main"})
    assert r.status_code == 200
    assert pconfig.parser_tdl_ns == "tdl-main"


async def test_body_stream_cap_413(client):
    """伪造小 Content-Length、实际大 body：流式累计兜底必须 413。"""
    r = await client.put(
        "/parser/admin/api/config",
        headers={**AUTH, "Content-Type": "application/json", "Content-Length": "16"},
        content=b'{"parser_max_size": 50, "pad": "' + b"A" * 70000 + b'"}',
    )
    assert r.status_code == 413


# ── meta ────────────────────────────────────────────────────────────


async def test_meta_payload_shape(client, monkeypatch):
    from nonebot_plugin_parser.matchers import auth

    monkeypatch.setattr(auth, "_GRANTS", {"global": {"10086": []}, "groups": {"QQClient_42": {"10010": ["强制解析"]}}})
    r = await client.get("/parser/admin/api/meta", headers=AUTH)
    assert r.status_code == 200
    body = r.json()
    assert body["platforms"], "平台目录为空"
    douyin = next(p for p in body["platforms"] if p["value"] == "douyin")
    assert douyin["name"] == "抖音"
    assert isinstance(body["global_disabled"], list)
    assert set(body["config"])
    assert all({"type", "value", "overridden", "env_value"} <= set(v) for v in body["config"].values())
    assert body["blacklist"] == []
    assert body["grants"]["global"] == {"10086": []}


def test_page_javascript_parses(tmp_path):
    """回归：PAGE_HTML 是 Python 三引号字符串，会把 JS 里的 ``\\n`` 等转义解释成
    真实控制字符，字符串字面量被截断 → 整页 JS SyntaxError，而 HTML/HTTP 层单测
    全绿（2026-12-25 实测翻车：g.bots.join("\\n") 在服务页炸 "Invalid or unexpected
    token"）。用 ``node --check`` 对内联脚本做真语法校验兜住这类盲区
    （本地与 GitHub runner 均预装 node；缺席则 skip）。"""
    import re
    import shutil
    import subprocess

    from nonebot_plugin_parser.admin_page.page import PAGE_HTML

    if shutil.which("node") is None:
        pytest.skip("node 不可用，跳过内联 JS 语法校验")
    m = re.search(r"<script>(.*)</script>", PAGE_HTML, re.DOTALL)
    assert m, "PAGE_HTML 未找到内联脚本"
    js_file = tmp_path / "admin_inline.js"
    js_file.write_text(m.group(1), encoding="utf-8")
    r = subprocess.run(["node", "--check", str(js_file)], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, f"管理页内联 JS 语法错误: {r.stderr[:500]}"
    # 反斜杠转义被 Python 吞掉的直接信号：JS 段内不允许出现裸控制字符
    assert not any(c in m.group(1) for c in ("\r", "\x0b", "\x0c"))


# ── 实时群列表 ──────────────────────────────────────────────────────


class _FakeScope(str, enum.Enum):
    """行为对齐 uninfo 的 StrEnum（f-string 产出 value）。"""

    qq_client = "QQClient"

    def __str__(self) -> str:
        return self.value


class _FakeScene:
    def __init__(self, id: str, name: str):
        self.id = id
        self.name = name
        self.is_group = True
        self.is_private = False


class _FakeAdapter:
    def get_name(self) -> str:
        return "OneBot v11"


class _FakeBot:
    def __init__(self, self_id: str):
        self.self_id = self_id
        self.adapter = _FakeAdapter()


class _FakeInterface:
    def __init__(self, scenes: list[_FakeScene]):
        self._scenes = scenes

    def basic_info(self) -> dict[str, Any]:
        return {"self_id": "10000", "adapter": "onebot11", "scope": _FakeScope.qq_client}

    async def get_scenes(self, scene_type: Any, **_: Any) -> list[_FakeScene]:
        return self._scenes


async def test_groups_realtime_online_only(client, monkeypatch):
    """在线群实时采集 + 群键口径与 get_group_key 一致 + 离线群不再呈现（只显示在线群聊）。"""
    from types import SimpleNamespace

    import nonebot as nb
    import nonebot_plugin_uninfo as uninfo

    import nonebot_plugin_parser.platform_switch as ps_mod
    from nonebot_plugin_parser.platform_switch import get_group_key
    from nonebot_plugin_parser.douyin_slides_switch import set_slides_legacy_mode_for

    expected_key = f"{_FakeScope.qq_client}_123"
    scenes = [_FakeScene("123", "测试群"), _FakeScene("456", "二号群")]
    monkeypatch.setattr(nb, "get_bots", lambda: {"10000": _FakeBot("10000")})
    monkeypatch.setattr(uninfo, "get_interface", lambda bot: _FakeInterface(scenes))

    # 预置：离线定制群（无 bot 在线）+ 在线群定制 + slides
    ps_mod._DISABLED_PLATFORMS_DICT["QQClient_999"] = {"nga"}
    set_slides_legacy_mode_for("QQClient_123", True)

    r = await client.get("/parser/admin/api/groups", headers=AUTH)
    assert r.status_code == 200
    body = r.json()
    assert len(body["bots"]) == 1
    assert body["bots"][0]["error"] is None
    by_key = {g["group_key"]: g for g in body["groups"]}
    # 群键口径：与消息链路 get_group_key 完全一致（同 f-string 形态，跨枚举字符串化行为）
    assert get_group_key(SimpleNamespace(scope=_FakeScope.qq_client, scene_path="123")) == expected_key
    assert expected_key in by_key, f"群键口径不一致: {list(by_key)}"
    g = by_key[expected_key]
    assert g["online"]
    assert g["bots"] == ["10000"]
    assert g["name"] == "测试群"
    assert g["slides_legacy"] is True
    assert g["disabled"] == []
    # 离线群不再呈现（群列表只显示在线群聊）；其残留设置仍在本地 JSON 中自然休眠
    assert "QQClient_999" not in by_key
    assert ps_mod._DISABLED_PLATFORMS_DICT.get("QQClient_999") == {"nga"}
    assert all(gg["online"] for gg in body["groups"])


async def test_groups_bot_error_isolated(client, monkeypatch):
    """单 bot 查询失败不连坐整页，错误落在该 bot 行。"""
    import nonebot as nb
    import nonebot_plugin_uninfo as uninfo

    class _Boom:
        self_id = "boom"
        adapter = _FakeAdapter()

    monkeypatch.setattr(nb, "get_bots", lambda: {"boom": _Boom()})
    monkeypatch.setattr(uninfo, "get_interface", lambda bot: None)

    r = await client.get("/parser/admin/api/groups", headers=AUTH)
    assert r.status_code == 200
    body = r.json()
    assert body["bots"][0]["error"]
    assert "uninfo" in body["bots"][0]["error"]
    assert body["groups"] == []


# ── 群级 / 全局开关写入 ─────────────────────────────────────────────


async def test_put_group_settings_disabled_and_slides(client):
    key = "QQClient_42"
    r = await client.put(
        f"/parser/admin/api/groups/{key}",
        headers=AUTH,
        json={"disabled": ["douyin", "bilibili"], "slides_legacy": True},
    )
    assert r.status_code == 200
    from nonebot_plugin_parser.platform_switch import group_disabled_platforms
    from nonebot_plugin_parser.douyin_slides_switch import is_slides_legacy_group

    assert group_disabled_platforms(key) == {"douyin", "bilibili"}
    assert is_slides_legacy_group(key) is True

    # 整组替换语义：新集合覆盖旧集合
    r = await client.put(
        f"/parser/admin/api/groups/{key}", headers=AUTH, json={"disabled": ["weibo"], "slides_legacy": False}
    )
    assert r.status_code == 200
    assert group_disabled_platforms(key) == {"weibo"}
    assert is_slides_legacy_group(key) is False

    # 空集合 = 清空定制，键整移除
    r = await client.put(f"/parser/admin/api/groups/{key}", headers=AUTH, json={"disabled": []})
    assert r.status_code == 200
    assert group_disabled_platforms(key) == set()


async def test_put_group_settings_unknown_platform_422(client):
    r = await client.put("/parser/admin/api/groups/QQClient_42", headers=AUTH, json={"disabled": ["not-a-platform"]})
    assert r.status_code == 422


async def test_put_group_settings_invalid_key_422(client):
    for bad in ("*", "含 空格 key", "a" * 200):
        r = await client.put(f"/parser/admin/api/groups/{bad}", headers=AUTH, json={"slides_legacy": True})
        assert r.status_code == 422, bad


async def test_global_platform_switch_affects_groups(client):
    """全局通配：所有群生效、私聊不受限、群级并入判定。"""
    from nonebot_plugin_parser.platform_switch import global_disabled_platforms, combined_disabled_platforms

    r = await client.put("/parser/admin/api/global", headers=AUTH, json={"platform": "douyin", "enabled": False})
    assert r.status_code == 200
    assert global_disabled_platforms() == {"douyin"}
    assert combined_disabled_platforms("QQClient_42") == {"douyin"}

    # 群级定制叠加
    await client.put("/parser/admin/api/groups/QQClient_42", headers=AUTH, json={"disabled": ["nga"]})
    assert combined_disabled_platforms("QQClient_42") == {"douyin", "nga"}

    # 再开：全局键清掉 douyin（群级 nga 不受影响）
    r = await client.put("/parser/admin/api/global", headers=AUTH, json={"platform": "douyin", "enabled": True})
    assert r.status_code == 200
    assert global_disabled_platforms() == set()
    assert combined_disabled_platforms("QQClient_42") == {"nga"}


async def test_global_all_switch(client):
    from nonebot_plugin_parser.platform_switch import global_disabled_platforms

    await client.put("/parser/admin/api/global", headers=AUTH, json={"platform": "nga", "enabled": False})
    r = await client.put("/parser/admin/api/global/all", headers=AUTH, json={"enabled": True})
    assert r.status_code == 200
    assert r.json()["changed"] is True
    assert global_disabled_platforms() == set()

    r = await client.put("/parser/admin/api/global/all", headers=AUTH, json={"enabled": False})
    assert r.status_code == 200
    assert global_disabled_platforms()
    assert len(global_disabled_platforms()) > 20


# ── 运行时配置覆盖 ──────────────────────────────────────────────────


async def test_config_put_valid_and_persisted(client, tmp_path, monkeypatch):
    from nonebot_plugin_parser.config import pconfig

    # API 会热改真实 pconfig 单例：pin 起始值，用例结束由 monkeypatch 还原，不泄漏给其它用例
    monkeypatch.setattr(pconfig, "parser_max_size", 90)
    r = await client.put("/parser/admin/api/config", headers=AUTH, json={"parser_max_size": 50})
    assert r.status_code == 200
    assert pconfig.parser_max_size == 50
    saved_file = tmp_path / "runtime_overrides.json"
    assert saved_file.exists()
    assert '"parser_max_size": 50' in saved_file.read_text(encoding="utf-8")

    # 整模型校验约束生效：ge=1 的字段传 0 → 422
    r = await client.put("/parser/admin/api/config", headers=AUTH, json={"parser_max_size": 0})
    assert r.status_code == 422
    assert pconfig.parser_max_size == 50  # 坏值不落内存

    # 白名单外键拒绝
    r = await client.put("/parser/admin/api/config", headers=AUTH, json={"parser_api_token": "x"})
    assert r.status_code == 422


async def test_config_delete_restores_env_baseline(client, tmp_path, monkeypatch):
    """「恢复默认」：移除覆盖后内存值回落启动期基线（.env 值）。"""
    import json as _json

    from nonebot_plugin_parser import overrides as overrides_mod
    from nonebot_plugin_parser.config import pconfig

    # 模拟启动基线（setitem 自动还原，不向模块级 dict 泄漏）
    monkeypatch.setitem(overrides_mod._ENV_BASELINE, "parser_max_size", 90)
    r = await client.put("/parser/admin/api/config", headers=AUTH, json={"parser_max_size": 66})
    assert r.status_code == 200
    assert pconfig.parser_max_size == 66

    r = await client.request("DELETE", "/parser/admin/api/config", headers=AUTH, json={"keys": ["parser_max_size"]})
    assert r.status_code == 200
    assert pconfig.parser_max_size == 90
    assert _json.loads((tmp_path / "runtime_overrides.json").read_text(encoding="utf-8")) == {}


async def test_config_first_override_captures_baseline(client, tmp_path, monkeypatch):
    """全新部署（启动时无覆盖文件）首改即留底：「恢复默认」不能静默失效。"""
    from nonebot_plugin_parser import overrides as overrides_mod
    from nonebot_plugin_parser.config import pconfig

    monkeypatch.setattr(pconfig, "parser_max_size", 90)  # pin 起始值，结束自动还原
    # 模拟"启动时无覆盖文件 → 基线未留底"：清空基线后直接走管理页首改
    monkeypatch.delitem(overrides_mod._ENV_BASELINE, "parser_max_size")
    r = await client.put("/parser/admin/api/config", headers=AUTH, json={"parser_max_size": 55})
    assert r.status_code == 200
    assert overrides_mod._ENV_BASELINE["parser_max_size"] == 90  # 首改已留底
    assert pconfig.parser_max_size == 55

    r = await client.request("DELETE", "/parser/admin/api/config", headers=AUTH, json={"keys": ["parser_max_size"]})
    assert r.status_code == 200
    assert pconfig.parser_max_size == 90  # 内存值真的回落了


async def test_config_rejects_non_finite_numbers(client):
    """裸 body 的 Infinity/NaN 字面量可穿过 json 解析与 ge 约束，必须显式拒绝。

    浏览器 JSON.stringify 会把 Infinity 变 null（到不了这里），攻击路径是
    curl 等客户端直接发裸 body——故用 raw content 打真实形态。
    """
    raw_headers = {**AUTH, "Content-Type": "application/json"}
    r = await client.put("/parser/admin/api/config", headers=raw_headers, content=b'{"parser_max_size": Infinity}')
    assert r.status_code == 422
    r = await client.put("/parser/admin/api/config", headers=raw_headers, content=b'{"parser_parse_retry_delay": NaN}')
    assert r.status_code == 422


async def test_apply_saved_overrides_filters_and_applies(tmp_path, monkeypatch):
    """启动语义：白名单键经整模型校验后应用，白名单外键跳过（容错不炸启动）。"""
    import json as _json

    from nonebot_plugin_parser import overrides as overrides_mod
    from nonebot_plugin_parser.config import pconfig

    (tmp_path / "runtime_overrides.json").write_text(
        _json.dumps({"parser_max_size": 77, "parser_not_in_allowlist": 1}),
        encoding="utf-8",
    )
    monkeypatch.setattr(overrides_mod, "overrides_path", lambda _: tmp_path / "runtime_overrides.json")
    # 基线留底读到的是"当前值"；结束后由 monkeypatch 还原，不污染其它用例
    monkeypatch.setattr(pconfig, "parser_max_size", 90)

    out = overrides_mod.apply_saved_overrides(pconfig)
    assert out == ["parser_max_size"]
    assert pconfig.parser_max_size == 77


async def test_config_string_prefix_roundtrip(client, tmp_path, monkeypatch):
    """解析前缀：字符串键往返 + 「恢复默认」回落。"""
    import json as _json

    from nonebot_plugin_parser.config import pconfig

    monkeypatch.setattr(pconfig, "parser_force_prefix", "")  # pin + 自动还原
    r = await client.put("/parser/admin/api/config", headers=AUTH, json={"parser_force_prefix": "jx"})
    assert r.status_code == 200
    assert pconfig.parse_prefix == "jx"
    saved = _json.loads((tmp_path / "runtime_overrides.json").read_text(encoding="utf-8"))
    assert saved["parser_force_prefix"] == "jx"

    # meta 里的展示值与覆盖标记
    meta = (await client.get("/parser/admin/api/meta", headers=AUTH)).json()
    entry = meta["config"]["parser_force_prefix"]
    assert entry["type"] == "string"
    assert entry["value"] == "jx"
    assert entry["overridden"] is True

    r = await client.request("DELETE", "/parser/admin/api/config", headers=AUTH, json={"keys": ["parser_force_prefix"]})
    assert r.status_code == 200
    assert pconfig.parse_prefix == ""


async def test_config_enum_and_list_roundtrip(client, tmp_path, monkeypatch):
    """B站画质(枚举)/编码(枚举列表, 兼容短名)/缓存跳过列表：名称落盘、成员入内存。"""
    import json as _json

    from bilibili_api.video import VideoCodecs, VideoQuality

    from nonebot_plugin_parser.config import pconfig

    monkeypatch.setattr(pconfig, "parser_bili_video_quality", VideoQuality._1080P)
    monkeypatch.setattr(pconfig, "parser_bili_video_codes", [VideoCodecs.AVC, VideoCodecs.AV1, VideoCodecs.HEV])
    monkeypatch.setattr(pconfig, "parser_rcache_skip_keywords", ["live.bili"])

    # 枚举选项已导出、当前值为成员名形态
    meta = (await client.get("/parser/admin/api/meta", headers=AUTH)).json()
    q = meta["config"]["parser_bili_video_quality"]
    assert q["type"] == "enum"
    assert q["options"]
    assert q["value"] == VideoQuality._1080P.name

    # 枚举：按成员名写入
    r = await client.put(
        "/parser/admin/api/config", headers=AUTH, json={"parser_bili_video_quality": VideoQuality._720P.name}
    )
    assert r.status_code == 200
    assert pconfig.parser_bili_video_quality is VideoQuality._720P

    # 列表(枚举成员)：短名兼容口径与 config.py 一致（av01 → AV1）
    r = await client.put("/parser/admin/api/config", headers=AUTH, json={"parser_bili_video_codes": ["avc", "av01"]})
    assert r.status_code == 200
    assert pconfig.parser_bili_video_codes == [VideoCodecs.AVC, VideoCodecs.AV1]

    # 列表(纯字符串)：接受逗号串形态
    r = await client.put(
        "/parser/admin/api/config", headers=AUTH, json={"parser_rcache_skip_keywords": "live.bili, live.douyin"}
    )
    assert r.status_code == 200
    assert pconfig.parser_rcache_skip_keywords == ["live.bili", "live.douyin"]

    # 落盘全部为 JSON 安全形态（成员名）
    saved = _json.loads((tmp_path / "runtime_overrides.json").read_text(encoding="utf-8"))
    assert saved["parser_bili_video_quality"] == VideoQuality._720P.name
    assert saved["parser_bili_video_codes"] == ["AVC", "AV1"]
    assert saved["parser_rcache_skip_keywords"] == ["live.bili", "live.douyin"]

    # 非法枚举成员名 / 非法编码短名 → 422 且内存不变
    r = await client.put("/parser/admin/api/config", headers=AUTH, json={"parser_bili_video_quality": "NOT_A_QUALITY"})
    assert r.status_code == 422
    r = await client.put("/parser/admin/api/config", headers=AUTH, json={"parser_bili_video_codes": ["avc", "nope"]})
    assert r.status_code == 422
    assert pconfig.parser_bili_video_codes == [VideoCodecs.AVC, VideoCodecs.AV1]


async def test_config_number_keys_roundtrip(client, tmp_path, monkeypatch):
    """新增数值键（API TTL/配额、rcache TTL）受 Field 约束保护。"""
    from nonebot_plugin_parser.config import pconfig

    monkeypatch.setattr(pconfig, "parser_api_task_ttl", 3600)
    r = await client.put("/parser/admin/api/config", headers=AUTH, json={"parser_api_task_ttl": 7200})
    assert r.status_code == 200
    assert pconfig.parser_api_task_ttl == 7200
    # ge=60：低于下限 422，坏值不落内存
    r = await client.put("/parser/admin/api/config", headers=AUTH, json={"parser_api_task_ttl": 10})
    assert r.status_code == 422
    assert pconfig.parser_api_task_ttl == 7200


_REACTION_DEFAULTS = {"fail": "10060", "resolving": "424", "done": "144"}


async def test_reaction_emojis_roundtrip(client, tmp_path, monkeypatch):
    """表情回应 dict 键：部分更新保留其它状态、非数字 id 422、坏 JSON 422、落盘 JSON。"""
    import json as _json

    from nonebot_plugin_parser import overrides as overrides_mod
    from nonebot_plugin_parser.config import pconfig

    monkeypatch.setattr(pconfig, "parser_reaction_emojis", dict(_REACTION_DEFAULTS))
    monkeypatch.setitem(overrides_mod._ENV_BASELINE, "parser_reaction_emojis", dict(_REACTION_DEFAULTS))

    # 部分更新：只改 resolving，其它状态保留
    r = await client.put(
        "/parser/admin/api/config", headers=AUTH, json={"parser_reaction_emojis": {"resolving": "128064"}}
    )
    assert r.status_code == 200
    emojis = pconfig.reaction_emojis
    assert emojis == {"fail": "10060", "resolving": "128064", "done": "144"}

    # meta 展示 dict 形态
    meta = (await client.get("/parser/admin/api/meta", headers=AUTH)).json()
    entry = meta["config"]["parser_reaction_emojis"]
    assert entry["type"] == "dict"
    assert entry["value"] == {"fail": "10060", "resolving": "128064", "done": "144"}

    # 非数字 id → 422 且内存不变；坏 JSON 串 → 422
    r = await client.put("/parser/admin/api/config", headers=AUTH, json={"parser_reaction_emojis": {"done": "🎉"}})
    assert r.status_code == 422
    assert pconfig.reaction_emojis["done"] == "144"
    r = await client.put(
        "/parser/admin/api/config",
        headers={**AUTH, "Content-Type": "application/json"},
        content=b'{"parser_reaction_emojis": "{bad json"}',
    )
    assert r.status_code == 422

    # 落盘 JSON 安全（dict of str）
    saved = _json.loads((tmp_path / "runtime_overrides.json").read_text(encoding="utf-8"))
    assert saved["parser_reaction_emojis"]["resolving"] == "128064"

    # 恢复默认：整条回落基线
    r = await client.request(
        "DELETE", "/parser/admin/api/config", headers=AUTH, json={"keys": ["parser_reaction_emojis"]}
    )
    assert r.status_code == 200
    assert pconfig.reaction_emojis == _REACTION_DEFAULTS


async def test_reaction_helper_uses_config(monkeypatch):
    """消费点：QQ/OneBot 路径用配置的 id，其它适配器走 unicode 回退。"""
    from types import SimpleNamespace

    import nonebot_plugin_alconna.uniseg as uniseg_mod
    from nonebot_plugin_alconna import SupportAdapter

    from nonebot_plugin_parser.config import pconfig
    from nonebot_plugin_parser.helper import EMOJI_MAP, UniHelper

    captured: list[str] = []

    async def _fake_reaction(emoji, message_id=None):
        captured.append(emoji)

    monkeypatch.setattr(pconfig, "parser_reaction_emojis", {"fail": "10060", "resolving": "128064", "done": "144"})
    monkeypatch.setattr(uniseg_mod, "get_message_id", lambda event: "12345")
    monkeypatch.setattr(uniseg_mod, "get_target", lambda event: SimpleNamespace(adapter=SupportAdapter.onebot11))
    monkeypatch.setattr(uniseg_mod, "message_reaction", _fake_reaction)

    event = object()
    await UniHelper.message_reaction(event, "resolving")
    assert captured[-1] == "128064"  # QQ 路径用配置的 id

    monkeypatch.setattr(uniseg_mod, "get_target", lambda event: SimpleNamespace(adapter=SupportAdapter.telegram))
    await UniHelper.message_reaction(event, "resolving")
    assert captured[-1] == EMOJI_MAP["resolving"]  # 其它适配器走 unicode 回退


# ── 黑名单 ──────────────────────────────────────────────────────────


async def test_blacklist_add_remove_and_conflict(client, monkeypatch):
    from nonebot_plugin_parser.config import gconfig

    monkeypatch.setattr(gconfig, "superusers", {"999"})
    r = await client.put("/parser/admin/api/blacklist", headers=AUTH, json={"user_id": "12345", "action": "add"})
    assert r.status_code == 200
    assert r.json()["blacklist"] == ["12345"]
    # 重复添加 → 409
    r = await client.put("/parser/admin/api/blacklist", headers=AUTH, json={"user_id": "12345", "action": "add"})
    assert r.status_code == 409
    # SUPERUSER 拒拉黑
    r = await client.put("/parser/admin/api/blacklist", headers=AUTH, json={"user_id": "999", "action": "add"})
    assert r.status_code == 422
    # 移除
    r = await client.put("/parser/admin/api/blacklist", headers=AUTH, json={"user_id": "12345", "action": "remove"})
    assert r.status_code == 200
    assert r.json()["blacklist"] == []


# ── 用户列表 / 授权写入 / 群定制删除 ────────────────────────────────


class _FakeMemberUser:
    def __init__(self, id: str, name: str | None = None, nick: str | None = None):
        self.id = id
        self.name = name
        self.nick = nick


class _FakeMember:
    def __init__(self, user: _FakeMemberUser, nick: str | None = None):
        self.user = user
        self.nick = nick


class _FakeGroupInterface:
    """群列表 + 群成员双能力 fake（collect_group_members 会先走 collect_groups）。"""

    def __init__(
        self,
        scenes: list[_FakeScene],
        members_by_group: dict[str, list[_FakeMember]] | None = None,
        *,
        members_raise: bool = False,
    ):
        self._scenes = scenes
        self._members = members_by_group or {}
        self._raise = members_raise

    def basic_info(self) -> dict[str, Any]:
        return {"self_id": "10000", "adapter": "onebot11", "scope": _FakeScope.qq_client}

    async def get_scenes(self, scene_type: Any, **_: Any) -> list[_FakeScene]:
        return self._scenes

    async def get_members(self, scene_type: Any, scene_id: str, **_: Any) -> list[_FakeMember]:
        if self._raise:
            raise RuntimeError("napcat exploded")
        return self._members.get(scene_id, [])


async def test_users_group_members_merged(client, monkeypatch):
    """群成员采集：指定群只取该群；缺省合并全部在线群并跨群去重；群名片优先。"""
    import nonebot as nb
    import nonebot_plugin_uninfo as uninfo

    scenes = [_FakeScene("123", "测试群"), _FakeScene("456", "二号群")]
    members = {
        "123": [
            _FakeMember(_FakeMemberUser("111", "张三"), nick="群名片甲"),
            _FakeMember(_FakeMemberUser("222", "李四")),
            _FakeMember(_FakeMemberUser("10000", "bot自己")),
        ],
        "456": [_FakeMember(_FakeMemberUser("111", "张三")), _FakeMember(_FakeMemberUser("333"))],
    }
    monkeypatch.setattr(nb, "get_bots", lambda: {"10000": _FakeBot("10000")})
    monkeypatch.setattr(uninfo, "get_interface", lambda bot: _FakeGroupInterface(scenes, members))

    # 指定群：只取该群成员，群名片优先于昵称，bot 自身排除
    r = await client.get("/parser/admin/api/users", headers=AUTH, params={"group_key": "QQClient_123"})
    assert r.status_code == 200
    body = r.json()
    assert body["users"] == [
        {"user_id": "111", "name": "群名片甲", "groups": ["测试群"]},
        {"user_id": "222", "name": "李四", "groups": ["测试群"]},
    ]
    assert body["bots"][0]["members"] == 2
    assert body["bots"][0]["error"] is None

    # 缺省：合并全部在线群，跨群去重（111 出现在两群）
    r = await client.get("/parser/admin/api/users", headers=AUTH)
    assert r.status_code == 200
    body = r.json()
    assert body["users"] == [
        {"user_id": "111", "name": "群名片甲", "groups": ["测试群", "二号群"]},
        {"user_id": "222", "name": "李四", "groups": ["测试群"]},
        {"user_id": "333", "name": "", "groups": ["二号群"]},
    ]


async def test_users_unknown_group_422(client, monkeypatch):
    """指定不在线/不存在的群 → 422。"""
    import nonebot as nb
    import nonebot_plugin_uninfo as uninfo

    monkeypatch.setattr(nb, "get_bots", lambda: {"10000": _FakeBot("10000")})
    monkeypatch.setattr(uninfo, "get_interface", lambda bot: _FakeGroupInterface([], {}))
    r = await client.get("/parser/admin/api/users", headers=AUTH, params={"group_key": "QQClient_999"})
    assert r.status_code == 422


async def test_users_protocol_error_isolated(client, monkeypatch):
    """协议端异常的 (bot, 群) 保留错误行，不静默消失。"""
    import nonebot as nb
    import nonebot_plugin_uninfo as uninfo

    scenes = [_FakeScene("123", "测试群")]
    monkeypatch.setattr(nb, "get_bots", lambda: {"10000": _FakeBot("10000")})
    monkeypatch.setattr(uninfo, "get_interface", lambda bot: _FakeGroupInterface(scenes, {}, members_raise=True))

    r = await client.get("/parser/admin/api/users", headers=AUTH)
    assert r.status_code == 200
    body = r.json()
    assert body["bots"][0]["error"] == "群成员查询失败(协议端异常)"
    assert body["users"] == []


async def test_grants_write_roundtrip(client, monkeypatch):
    """页面授权写路径：语义键/命令名归一、群组授权、409 重复、撤销语义。"""
    r = await client.put(
        "/parser/admin/api/grants", headers=AUTH, json={"user_id": "222", "items": ["强制解析", "parqq登录"]}
    )
    assert r.status_code == 200
    assert r.json()["grants"]["global"]["222"] == ["强制解析", "qq登录"]

    r = await client.put(
        "/parser/admin/api/grants", headers=AUTH, json={"user_id": "222", "items": [], "group_key": "QQClient_42"}
    )
    assert r.status_code == 200
    assert r.json()["grants"]["groups"]["QQClient_42"]["222"] == []

    # 重复授权 → 409
    r = await client.put(
        "/parser/admin/api/grants", headers=AUTH, json={"user_id": "222", "items": ["强制解析", "qq登录"]}
    )
    assert r.status_code == 409

    # 群组撤销：当前为「全部授权」（空列表），指定 items 也会整条撤销
    r = await client.request(
        "DELETE",
        "/parser/admin/api/grants",
        headers=AUTH,
        json={"user_id": "222", "items": ["强制解析"], "group_key": "QQClient_42"},
    )
    assert r.status_code == 200
    assert "QQClient_42" not in r.json()["grants"]["groups"]

    # 全局撤销
    r = await client.request(
        "DELETE", "/parser/admin/api/grants", headers=AUTH, json={"user_id": "222", "group_key": None}
    )
    assert r.status_code == 200
    assert r.json()["grants"]["global"] == {}


async def test_grants_validation_422(client):
    for body, status in (
        ({"user_id": "  ", "items": []}, 422),
        ({"user_id": "222", "items": ["不存在的受控项"]}, 422),
        ({"user_id": "222", "items": [], "group_key": "*"}, 422),
        ({"user_id": "222", "items": [], "group_key": "a" * 200}, 422),
    ):
        r = await client.put("/parser/admin/api/grants", headers=AUTH, json=body)
        assert r.status_code == status, body


async def test_group_settings_delete(client, monkeypatch):
    """删除群定制：离线残留群从列表消失，重复删除 409；不影响其它群。"""
    import nonebot_plugin_parser.platform_switch as ps_mod
    from nonebot_plugin_parser.douyin_slides_switch import (
        legacy_group_keys,
        is_slides_legacy_group,
        set_slides_legacy_mode_for,
    )

    ps_mod._DISABLED_PLATFORMS_DICT["QQClient_999"] = {"nga", "douyin"}
    ps_mod._DISABLED_PLATFORMS_DICT["QQClient_888"] = {"weibo"}
    set_slides_legacy_mode_for("QQClient_999", True)

    r = await client.request("DELETE", "/parser/admin/api/groups/QQClient_999", headers=AUTH)
    assert r.status_code == 200
    assert ps_mod._DISABLED_PLATFORMS_DICT.get("QQClient_999") is None
    assert is_slides_legacy_group("QQClient_999") is False
    assert "QQClient_999" not in legacy_group_keys()
    assert ps_mod._DISABLED_PLATFORMS_DICT.get("QQClient_888") == {"weibo"}  # 其它群不受影响

    r = await client.request("DELETE", "/parser/admin/api/groups/QQClient_999", headers=AUTH)
    assert r.status_code == 409  # 无定制可删
