"""会话画像进结果缓存键（F03b/c）。

对应 2026-12 架构审计 F03 的 b + c 两块：
- b. 抖音图文是否合成幻灯片由群级开关决定，缓存键只有 URL 时默认群与
  「逐项发送」群的产物互踩；
- c. 同一机制还会绕过群管平台开关：默认群种的条目会被关了该平台的群重放。

键统一为 ``(命中串, 会话画像)``；跨机键把画像 token（画像 repr 的 sha256 前 8 位）
拼进 ``url_key`` 输入，默认画像（含归一化的无定制群/私聊）保持存量键格式。
T-F03-3 ~ T-F03-7。

nonebot_plugin_parser.* 的 import 放测试函数内部（conftest 的 session fixture 先完成
插件加载）。
"""

import re
import hashlib
from typing import ClassVar

import pytest


class _Scene:
    def __init__(self, is_private: bool):
        self.is_private = is_private


def _session(group: str | None = None):
    """group=None → 私聊会话；否则群聊会话（群 key = ``{scope}_{scene_path}``）。"""

    class _S:
        scene = _Scene(is_private=group is None)
        scope = "qq"
        scene_path = group or "private-chat"
        user_id = "88888"

    return _S()


def _fake_result(render_image=None, **extra):
    from nonebot_plugin_parser.parsers import Author, Platform, ParseResult

    fields = {
        "platform": Platform(name="douyin", display_name="抖音"),
        "author": Author(name="test"),
        "title": "t",
        "url": "https://example.com",
        "contents": [],
        "graphics": [],
        "render_image": render_image,
    }
    fields.update(extra)
    return ParseResult(**fields)


@pytest.fixture
def profile_env(tmp_path, monkeypatch):
    """隔离开关存储与本地缓存：群开关数据指向临时状态，结束后清缓存。"""
    from nonebot_plugin_parser import matchers as matchers_mod
    from nonebot_plugin_parser import douyin_slides_switch, platform_switch

    monkeypatch.setattr(platform_switch, "_DISABLED_PLATFORMS_DICT", {})
    monkeypatch.setattr(douyin_slides_switch, "_LEGACY_GROUPS", set())
    matchers_mod.clear_result_cache()
    yield matchers_mod
    matchers_mod.clear_result_cache()


def _render(tmp_path):
    render = tmp_path / "render.png"
    render.write_bytes(b"png")
    return render


# ── T-F03-7：私聊与非消息上下文画像为 ()，与默认群共享缓存 ────────────


def test_profile_empty_for_private_and_none(profile_env):
    from nonebot_plugin_parser.session_profile import session_profile

    assert session_profile(None) == (), "非消息上下文（API / L2）为空画像"
    assert session_profile(_session(None)) == (), "私聊为空画像"


def test_profile_normalized_default_group_shares_cache(profile_env, tmp_path):
    """无任何群级定制的群归一为 ()：与私聊共享本地缓存（T-F03-7）。"""
    from nonebot_plugin_parser.matchers import _cache_result, _get_cached_result
    from nonebot_plugin_parser.session_profile import session_profile

    url = "https://v.douyin.com/share1"
    default_group = _session("group-default")
    assert session_profile(default_group) == (), "无定制的群 ≡ 默认画像"

    render = _render(tmp_path)
    key = (url, session_profile(default_group))
    _cache_result(key, _fake_result(render))
    hit = _get_cached_result((url, ()))
    assert hit is not None, "私聊（空画像）应命中默认群种的条目"


# ── T-F03-3：关平台群不命中默认群条目 ─────────────────────────────────


def test_disabled_platform_group_does_not_hit_default_entry(profile_env, tmp_path):
    from nonebot_plugin_parser import douyin_slides_switch, platform_switch
    from nonebot_plugin_parser.api import rcache
    from nonebot_plugin_parser.matchers import _cache_result, _get_cached_result
    from nonebot_plugin_parser.session_profile import profile_token, session_profile

    group_b = _session("group-b-soda-off")
    platform_switch._DISABLED_PLATFORMS_DICT["qq_group-b-soda-off"] = {"soda"}
    profile_b = session_profile(group_b)
    assert profile_b == (("soda",), False), "画像 = (已禁用平台有序快照, 是否逐项发送)"

    url = "https://v.douyin.com/share2"
    render = _render(tmp_path)
    _cache_result((url, ()), _fake_result(render))  # 群 A（默认画像）解析并缓存
    assert _get_cached_result((url, profile_b)) is None, "群 B（汽水被关）不得命中默认群条目（F03c）"

    _cache_result((url, profile_b), _fake_result(render))
    assert _get_cached_result((url, profile_b)) is not None, "同画像之间共享"

    # 跨机键：默认画像 token 为空串（存量键格式），非默认画像键不同
    assert rcache.make_key(url, profile_token(profile_b)) != rcache.make_key(url)
    assert rcache.make_key(url, profile_token(profile_b)) == rcache.make_key(url, profile_token(profile_b))


# ── T-F03-4：图文逐项发送群与默认群互不命中，同画像群共享 ─────────────


def test_slides_legacy_group_isolated_from_default(profile_env, tmp_path):
    from nonebot_plugin_parser import douyin_slides_switch
    from nonebot_plugin_parser.matchers import _cache_result, _get_cached_result
    from nonebot_plugin_parser.session_profile import session_profile

    group_c = _session("group-c-slides")
    douyin_slides_switch._LEGACY_GROUPS.add("qq_group-c-slides")
    group_d = _session("group-d-slides")
    douyin_slides_switch._LEGACY_GROUPS.add("qq_group-d-slides")

    profile_c = session_profile(group_c)
    assert profile_c == ((), True), "逐项发送群画像 = (空禁用集, True)"
    assert session_profile(group_d) == profile_c, "同画像的群 D 与群 C 同键"

    url = "https://v.douyin.com/slides1"
    render = _render(tmp_path)
    _cache_result((url, ()), _fake_result(render))  # 默认模式（合成幻灯片）群的条目
    assert _get_cached_result((url, profile_c)) is None, "逐项发送群不得命中合成模式条目（F03b）"

    _cache_result((url, profile_c), _fake_result(render))
    assert _get_cached_result((url, session_profile(group_d))) is not None, "群 D 能命中群 C 的条目"


# ── T-F03-5：默认画像下 make_key 输出与改动前逐字符相同 ───────────────


def test_make_key_default_profile_format_unchanged():
    from nonebot_plugin_parser.api import rcache
    from nonebot_plugin_parser.config import pconfig

    url = "https://example.com/watch/1"
    expected = f"pcache:v1:{rcache.cfg_fingerprint()}:{rcache.url_key(url)}"
    assert rcache.make_key(url) == expected, "默认画像必须保持存量键格式（存量条目不受影响）"
    assert rcache.make_key(url, "") == expected
    # 指纹变化会换键空间（与改动前行为一致）
    assert expected.startswith("pcache:v1:")


def test_profile_token_stable_and_bound_to_profile():
    from nonebot_plugin_parser.session_profile import profile_token

    assert profile_token(()) == "", "默认画像 token 为空串（键格式不变的前提）"
    p1 = ((("soda",),), False)
    p2 = ((), True)
    t1, t1b, t2 = profile_token(p1), profile_token(p1), profile_token(p2)
    assert t1 == t1b, "同一画像 token 稳定（跨机两端算出同一键）"
    assert t1 != t2, "不同画像 token 不同"
    assert len(t1) == 8
    assert t1 == hashlib.sha256(repr(p1).encode()).hexdigest()[:8], "token = 画像 repr 的 sha256 前 8 位"
    # 画像条目顺序影响 repr，构造时已 sorted 保证稳定
    assert profile_token(((("a", "b"),), False)) != profile_token(((("b", "a"),), False))


def test_disabled_platforms_snapshot_is_sorted_and_readonly(monkeypatch):
    from nonebot_plugin_parser import platform_switch
    from nonebot_plugin_parser.session_profile import session_profile

    monkeypatch.setitem(platform_switch._DISABLED_PLATFORMS_DICT, "qq_group-sorted", {"soda", "bilibili", "douyin"})
    profile = session_profile(_session("group-sorted"))
    assert profile[0] == ("bilibili", "douyin", "soda"), "快照有序（repr/token 稳定的前提）"


def test_disabled_platforms_for_returns_copy():
    from nonebot_plugin_parser.platform_switch import disabled_platforms_for

    snapshot = disabled_platforms_for("qq_group-copy")
    assert isinstance(snapshot, set)
    snapshot.add("x")
    assert "x" not in disabled_platforms_for("qq_group-copy"), "返回副本，调用方改动不回写内部状态"


def test_is_slides_legacy_group_readonly_accessor(monkeypatch):
    from nonebot_plugin_parser.douyin_slides_switch import is_slides_legacy_group

    assert is_slides_legacy_group("qq_group-none") is False
    monkeypatch.setattr("nonebot_plugin_parser.douyin_slides_switch._LEGACY_GROUPS", {"qq_group-legacy"})
    assert is_slides_legacy_group("qq_group-legacy") is True


# ── T-F03-6：跨 parser 路由与短链分支记最终 handler keyword ───────────


async def test_resolved_keyword_survives_cross_parser_route():
    """跨 parser 路由（``parse_with_redirect`` 内部转发到目标 parser 的
    ``parser.parse(keyword, searched)``）与 B 站自带短链分支（handler 内再
    ``self.parse(...)``）都经由 ``BaseParser.parse``，resolved_keyword 为
    最终 handler 的 keyword —— 这里用两个桩 parser 复现同一调用形态。"""
    from nonebot_plugin_parser.parsers import BaseParser, Platform, handle

    class _Outer(BaseParser):
        _abstract_parser = True

        platform: ClassVar[Platform] = Platform(name="stub-outer-prof", display_name="外层")

        @handle("stub.outer.prof", r"stub\.outer\.prof/\d+")
        async def _entry(self, searched):
            # 模拟短链跨 parser 路由：转发到内层 parser 的 parse（同 parse_with_redirect）
            inner = _Inner()
            return await inner.parse("stub.inner.prof", re.search(r"stub\.inner\.prof/\d+", "stub.inner.prof/9"))

    class _Inner(BaseParser):
        _abstract_parser = True

        platform: ClassVar[Platform] = Platform(name="stub-inner-prof", display_name="内层")

        @handle("stub.inner.prof", r"stub\.inner\.prof/\d+")
        async def _real(self, searched):
            return self.result(title="t", contents=[], graphics=[])

    outer = _Outer()
    result = await outer.parse("stub.outer.prof", re.search(r"stub\.outer\.prof/\d+", "stub.outer.prof/1"))
    assert result.resolved_keyword == "stub.inner.prof", "跨 parser 路由后为最终 handler 的 keyword"
