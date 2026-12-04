"""persist.JsonStore：模块级 JSON 存储的统一实现（F15）。

六处手写的「读盘 → 模块级容器 → 原子写回」已收敛到 :class:`persist.JsonStore`
（平台开关 / 抖音图文模式 / 用户授权 / 黑名单 / Telegram 白名单 / 失败记录）。
这里钉住两件事：

- JsonStore 自身的契约：``read`` 只读不写回、``load`` 写回绑定的容器名；文件缺失 /
  损坏 / 结构异常都经默认值 + normalizer 兜住，不抛；容器名与路径名在**调用时**解析
  （各存储模块的测试靠这一点把路径与容器替换到 tmp）；
- 六个存储迁移后口径不变：读盘时的结构修正规则、落盘的文件格式（存量数据文件必须
  原样可读）、模块级函数名与返回类型。

nonebot_plugin_parser.* 的 import 放测试函数内部。
"""

import json
from pathlib import Path

import pytest


def _store(namespace: dict, path: Path, **overrides):
    from nonebot_plugin_parser.persist import JsonStore

    namespace["_PATH"] = path
    namespace["_VALUE"] = None
    kwargs = {
        "context": "测试存储",
        "default": [],
        "normalizer": lambda data: sorted(data) if isinstance(data, list) else [],
        "serializer": lambda value: {"items": value},
    }
    kwargs.update(overrides)
    return JsonStore(namespace, "_VALUE", "_PATH", **kwargs)


@pytest.fixture(autouse=True)
def pinned_stores(monkeypatch):
    """用例后把六个模块级容器恢复成**原对象**。

    ``load()`` 会重绑模块属性；若某用例先 ``load()`` 再 ``monkeypatch.setattr`` 容器，
    monkeypatch 记下的「原值」就是 load 之后的对象，恢复时会让 platform_switch 与
    matchers.filter 各持一份不同的字典（后者在 import 时按值绑定）。
    """
    from nonebot_plugin_parser import failure_store, platform_switch, douyin_slides_switch
    from nonebot_plugin_parser.matchers import auth
    from nonebot_plugin_parser.matchers import filter as filter_mod

    for module, name in (
        (platform_switch, "_DISABLED_PLATFORMS_DICT"),
        (douyin_slides_switch, "_LEGACY_GROUPS"),
        (auth, "_GRANTS"),
        (auth, "_BLACKLIST"),
        (failure_store, "_failures"),
        (filter_mod, "_TG_WHITELIST_SET"),
    ):
        monkeypatch.setattr(module, name, module.__dict__[name])


# ── JsonStore 自身 ───────────────────────────────────────────────────


def test_read_does_not_touch_container(tmp_path):
    path = tmp_path / "s.json"
    path.write_text(json.dumps(["b", "a"]), encoding="utf-8")
    namespace: dict = {}
    store = _store(namespace, path)

    assert store.read() == ["a", "b"]
    assert namespace["_VALUE"] is None, "read 只读不写回"


def test_load_writes_back_container(tmp_path):
    path = tmp_path / "s.json"
    path.write_text(json.dumps(["b", "a"]), encoding="utf-8")
    namespace: dict = {}
    store = _store(namespace, path)

    loaded = store.load()

    assert loaded == ["a", "b"]
    assert namespace["_VALUE"] is loaded, "load 的结果就是容器的新值"
    assert store.value is loaded


@pytest.mark.parametrize("content", [None, "{not json", "[] truncated", "\xff\xfe"])
def test_missing_or_corrupt_file_falls_back(tmp_path, content):
    """文件不存在 / 损坏：经默认值再 normalizer，不抛（import 期调用，炸了整插件起不来）。"""
    path = tmp_path / "s.json"
    if content is not None:
        path.write_bytes(content.encode("latin-1") if isinstance(content, str) else content)
    store = _store({}, path)

    assert store.read() == []
    assert store.load() == []


def test_bad_structure_is_normalized(tmp_path):
    path = tmp_path / "s.json"
    path.write_text(json.dumps({"nope": 1}), encoding="utf-8")
    store = _store({}, path)

    assert store.read() == [], "结构异常由 normalizer 兜底"


def test_save_serializes_and_writes_atomically(tmp_path):
    path = tmp_path / "s.json"
    namespace: dict = {}
    store = _store(namespace, path)
    namespace["_VALUE"] = ["b", "a"]

    store.save()

    assert json.loads(path.read_text(encoding="utf-8")) == {"items": ["b", "a"]}
    assert [p.name for p in tmp_path.iterdir()] == ["s.json"], "临时文件不残留"


def test_container_and_path_are_resolved_at_call_time(tmp_path):
    """替换容器 / 路径后，save 与 load 立即按新名字工作 —— 各存储模块测试的隔离手段。"""
    first = tmp_path / "first.json"
    namespace: dict = {}
    store = _store(namespace, first)
    namespace["_VALUE"] = ["old"]
    store.save()

    second = tmp_path / "second.json"
    namespace["_PATH"] = second
    namespace["_VALUE"] = ["new"]
    store.save()

    assert json.loads(first.read_text(encoding="utf-8")) == {"items": ["old"]}
    assert json.loads(second.read_text(encoding="utf-8")) == {"items": ["new"]}
    second.write_text(json.dumps(["z"]), encoding="utf-8")
    assert store.load() == ["z"]
    assert namespace["_VALUE"] == ["z"]


# ── 六个存储迁移后口径不变 ───────────────────────────────────────────


def _write(path: Path, data) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def _read(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def test_disabled_platforms_store(tmp_path, monkeypatch):
    """平台开关：非 list 的群跳过、非 dict 重置为空；落盘 {群: [平台]}。"""
    from nonebot_plugin_parser import platform_switch as ps

    path = tmp_path / "disabled_platforms.json"
    monkeypatch.setattr(ps, "_DISABLED_PLATFORMS_PATH", path)

    _write(path, {"g1": ["bilibili"], "g2": "坏数据", "g3": ["weibo"]})
    assert ps.load_disabled_platforms() == {"g1": {"bilibili"}, "g3": {"weibo"}}
    assert ps._DISABLED_PLATFORMS_DICT == {"g1": {"bilibili"}, "g3": {"weibo"}}, "读盘结果写回模块级容器"

    _write(path, [])
    assert ps.load_disabled_platforms() == {}

    monkeypatch.setattr(ps, "_DISABLED_PLATFORMS_DICT", {"g9": {"weibo", "bilibili"}})
    ps.save_disabled_platforms()
    saved = _read(path)
    # set → list 的顺序不保证（与迁移前一致），只钉形态
    assert list(saved) == ["g9"]
    assert sorted(saved["g9"]) == ["bilibili", "weibo"]


def test_slides_legacy_store(tmp_path, monkeypatch):
    """抖音图文逐项发送：元素转 str、非 list 返回空；落盘排序后的 list。"""
    from nonebot_plugin_parser import douyin_slides_switch as ds

    path = tmp_path / "douyin_slides_legacy.json"
    monkeypatch.setattr(ds, "_LEGACY_GROUPS_PATH", path)

    _write(path, ["b", 1, "a"])
    assert ds.load_legacy_groups() == {"a", "b", "1"}
    assert ds._LEGACY_GROUPS == {"a", "b", "1"}

    _write(path, {"not": "a list"})
    assert ds.load_legacy_groups() == set()

    monkeypatch.setattr(ds, "_LEGACY_GROUPS", {"qq_2", "qq_1"})
    ds.save_legacy_groups()
    assert _read(path) == ["qq_1", "qq_2"], "落盘形态不变：排序 list"


def test_grants_store(tmp_path, monkeypatch):
    """用户授权：键转 str、空值归一为 []（= 全部授权）、非 dict 按空配置；落盘结构不变。"""
    from nonebot_plugin_parser.matchers import auth

    path = tmp_path / "user_grants.json"
    monkeypatch.setattr(auth, "_GRANTS_PATH", path)

    _write(path, {"global": {"u1": ["强制解析"], "u2": None}, "groups": {"g1": {"u3": "x"}}})
    auth._load_grants()
    assert auth._GRANTS == {"global": {"u1": ["强制解析"], "u2": []}, "groups": {"g1": {"u3": ["x"]}}}

    _write(path, [])
    auth._load_grants()
    assert auth._GRANTS == {"global": {}, "groups": {}}

    monkeypatch.setattr(auth, "_GRANTS", {"global": {"u1": []}, "groups": {"g1": {"u3": ["bilibili登录"]}}})
    auth._save_grants()
    assert _read(path) == {"global": {"u1": []}, "groups": {"g1": {"u3": ["bilibili登录"]}}}


def test_blacklist_store(tmp_path, monkeypatch):
    """黑名单：元素转 str、非 list 返回空；落盘排序后的 list。"""
    from nonebot_plugin_parser.matchers import auth

    path = tmp_path / "user_blacklist.json"
    monkeypatch.setattr(auth, "_BLACKLIST_PATH", path)

    _write(path, [10, "a"])
    auth._load_blacklist()
    assert auth._BLACKLIST == {"10", "a"}

    _write(path, "bad")
    auth._load_blacklist()
    assert auth._BLACKLIST == set()

    monkeypatch.setattr(auth, "_BLACKLIST", {"2", "1"})
    auth._save_blacklist()
    assert _read(path) == ["1", "2"]


def test_tg_whitelist_store(tmp_path, monkeypatch):
    """Telegram 白名单：load 返回 list 且不改内存集合；非 list 返回空；落盘 list。"""
    from nonebot_plugin_parser.matchers import filter as filter_mod

    path = tmp_path / "tg_whitelist.json"
    monkeypatch.setattr(filter_mod, "_TG_WHITELIST_PATH", path)
    in_memory = {"kept"}
    monkeypatch.setattr(filter_mod, "_TG_WHITELIST_SET", in_memory)

    _write(path, [7, "a"])
    assert sorted(filter_mod.load_tg_whitelist()) == ["7", "a"]
    assert filter_mod._TG_WHITELIST_SET is in_memory, "load_tg_whitelist 只读盘，不替换内存集合"

    _write(path, {"not": "a list"})
    assert filter_mod.load_tg_whitelist() == []

    filter_mod.save_tg_whitelist()
    assert _read(path) == ["kept"]


def test_failures_store(tmp_path, monkeypatch):
    """失败记录：非 dict 告警并重置为空；落盘原样 dict。"""
    from nonebot_plugin_parser import failure_store as fs

    path = tmp_path / "parse_failures.json"
    monkeypatch.setattr(fs, "_FAILURES_PATH", path)

    _write(path, {"u1": {"url": "u1", "count": 2}})
    assert fs._load_or_initialize() == {"u1": {"url": "u1", "count": 2}}

    _write(path, [1, 2])
    assert fs._load_or_initialize() == {}

    monkeypatch.setattr(fs, "_failures", {"u2": {"url": "u2"}})
    fs._save()
    assert _read(path) == {"u2": {"url": "u2"}}


def test_all_six_stores_share_one_implementation():
    """六个存储都是 JsonStore，且绑定在各自模块的全局名上（容器 / 路径调用时解析）。"""
    from nonebot_plugin_parser import failure_store, platform_switch, douyin_slides_switch
    from nonebot_plugin_parser.persist import JsonStore
    from nonebot_plugin_parser.matchers import auth
    from nonebot_plugin_parser.matchers import filter as filter_mod

    stores = {
        platform_switch: ("_STORE",),
        douyin_slides_switch: ("_STORE",),
        failure_store: ("_STORE",),
        auth: ("_GRANTS_STORE", "_BLACKLIST_STORE"),
        filter_mod: ("_TG_WHITELIST_STORE",),
    }
    bound = [(module, name) for module, names in stores.items() for name in names]
    assert len(bound) == 6
    for module, name in bound:
        store = getattr(module, name)
        assert isinstance(store, JsonStore), f"{module.__name__}.{name} 不是 JsonStore"
        assert store._namespace is module.__dict__, f"{module.__name__}.{name} 未绑定本模块的全局名"
        assert store.path == module.__dict__[store._path_attr]
