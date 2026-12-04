"""点歌选择状态存储单元测试（纯逻辑,无网络）。

覆盖:
- 存取基本流程
- 窗口期过期清理
- 用户隔离(A 的候选不影响 B)
- 场景隔离(同用户私聊/群各自独立)
- 覆盖语义(重新点歌覆盖旧候选)

注意: 插件一律在测试函数内 import (收集期 nonebot 尚未 init, 顶层 import
会炸 localstore, 见 tests/conftest.py)。ORDER_STORE 是模块级全局状态,
autouse 夹具在每个用例前后清空, 避免污染 xdist 同进程的其它用例。
"""

import time

import pytest


@pytest.fixture(autouse=True)
def _clean_order_store():
    """每个用例前后清空全局候选存储。"""
    from nonebot_plugin_parser.music_order import ORDER_STORE

    ORDER_STORE.clear_all()
    yield
    ORDER_STORE.clear_all()


def _make_item(platform: str = "netease", song_id: str = "1", name: str = "歌"):
    from nonebot_plugin_parser.music_search import SearchItem

    return SearchItem(platform=platform, song_id=song_id, name=name, artist="歌手")  # type: ignore[arg-type]


def test_save_and_get():
    """正常存取。"""
    from nonebot_plugin_parser.music_order import ORDER_STORE

    items = [_make_item(song_id=str(i), name=f"歌{i}") for i in range(3)]
    ORDER_STORE.save("u1", "s1", items, keyword="周杰伦")

    got = ORDER_STORE.get("u1", "s1")
    assert got is not None
    assert len(got.items) == 3
    assert got.keyword == "周杰伦"
    assert got.items[0].name == "歌0"


def test_get_nonexistent():
    """未存过的会话返回 None。"""
    from nonebot_plugin_parser.music_order import ORDER_STORE

    assert ORDER_STORE.get("nobody", "nowhere") is None


def test_expired_cleanup():
    """过期会话返回 None 并被清理。"""
    from nonebot_plugin_parser.music_order import ORDER_STORE, ORDER_EXPIRES_SECONDS

    ORDER_STORE.save("u1", "s1", [_make_item()], keyword="kw")
    # 模拟时间过了窗口期 + 1 秒: 直接构造一个过期 session
    future_created = time.time() - ORDER_EXPIRES_SECONDS - 1
    ORDER_STORE._sessions["u1@s1"].created_at = future_created
    assert ORDER_STORE.get("u1", "s1") is None
    # 确认已被清理
    assert "u1@s1" not in ORDER_STORE._sessions


def test_user_isolation():
    """A 的候选不影响 B。"""
    from nonebot_plugin_parser.music_order import ORDER_STORE

    ORDER_STORE.save("alice", "s1", [_make_item(name="A的歌")], keyword="kw")
    ORDER_STORE.save("bob", "s1", [_make_item(name="B的歌")], keyword="kw")

    a = ORDER_STORE.get("alice", "s1")
    b = ORDER_STORE.get("bob", "s1")
    assert a is not None
    assert b is not None
    assert a.items[0].name == "A的歌"
    assert b.items[0].name == "B的歌"


def test_scene_isolation():
    """同用户在不同场景(私聊/群)各自独立。"""
    from nonebot_plugin_parser.music_order import ORDER_STORE

    ORDER_STORE.save("u1", "private", [_make_item(name="私聊歌")], keyword="kw")
    ORDER_STORE.save("u1", "group1", [_make_item(name="群歌")], keyword="kw")

    p = ORDER_STORE.get("u1", "private")
    g = ORDER_STORE.get("u1", "group1")
    assert p is not None
    assert g is not None
    assert p.items[0].name == "私聊歌"
    assert g.items[0].name == "群歌"


def test_overwrite_semantics():
    """同 user@scene 再次保存覆盖旧候选。"""
    from nonebot_plugin_parser.music_order import ORDER_STORE

    ORDER_STORE.save("u1", "s1", [_make_item(name="旧")], keyword="kw1")
    ORDER_STORE.save("u1", "s1", [_make_item(name="新")], keyword="kw2")

    got = ORDER_STORE.get("u1", "s1")
    assert got is not None
    assert len(got.items) == 1
    assert got.items[0].name == "新"
    assert got.keyword == "kw2"


def test_clear():
    """主动清理。"""
    from nonebot_plugin_parser.music_order import ORDER_STORE

    ORDER_STORE.save("u1", "s1", [_make_item()], keyword="kw")
    assert ORDER_STORE.get("u1", "s1") is not None
    ORDER_STORE.clear("u1", "s1")
    assert ORDER_STORE.get("u1", "s1") is None


def test_order_session_is_expired():
    """OrderSession.is_expired 时间判断。"""
    from nonebot_plugin_parser.music_order import ORDER_EXPIRES_SECONDS, OrderSession

    sess = OrderSession(items=[], keyword="kw", created_at=time.time())
    assert not sess.is_expired()
    assert sess.is_expired(now=time.time() + ORDER_EXPIRES_SECONDS + 1)
