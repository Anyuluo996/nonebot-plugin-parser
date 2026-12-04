"""IgnoreException 在聊天链路按语义性提示处理。

背景（2026-12 审计坐实）：解析器把给用户看的文案放在 ``IgnoreException`` 里
（未找到该歌曲 / R18 未开启 / 平台未配置 / 时长超限），但 ``parser_handler`` 与
``matchers.music._music_select`` 只有 ``TipException`` 和通用 ``Exception`` 两支。
结果用户只收到 ❌，插件记带堆栈的 ERROR，记录还被当成故障写进 failure_store 进
L2 重试队列。

注意: nonebot_plugin_parser.* 的 import 放测试函数内部（conftest 的 session fixture
先完成 nonebot 初始化与插件加载）。
"""

import re
from types import SimpleNamespace

import pytest


class _MockScene:
    is_private = False
    id = "semantic-tip-group"


class _MockUser:
    id = "88888"


class _MockSession:
    scene = _MockScene()
    scope = "qq"
    scene_path = "semantic-tip-test-group"
    user = _MockUser()


class _FlakyMessage:
    def __init__(self):
        self.send_calls = 0

    async def send(self):
        self.send_calls += 1


class _StubRenderer:
    def __init__(self, messages):
        self._messages = messages

    async def render_messages(self, result):
        for message in self._messages:
            yield message


def _search_result(keyword: str, text: str, pattern: str):
    from nonebot_plugin_parser.matchers.rule import SearchResult

    return SearchResult(text=text, keyword=keyword, searched=re.search(pattern, text))


async def _handler_env(monkeypatch, tmp_path, *, exc: Exception):
    """跑 parser_handler 所需的全部桩；返回 (matchers 模块, 观测字典)。"""
    from nonebot_plugin_parser import matchers as matchers_mod
    from nonebot_plugin_parser.api import chat, store
    from nonebot_plugin_parser.parsers import Platform

    # 聊天任务记录落进 tmp，并打开记录开关（默认跟随 API 完整注册）
    monkeypatch.setattr(store, "_DB_PATH", tmp_path / "chat_tasks.db")
    monkeypatch.setattr(chat, "_recording_enabled", True)
    await store.init_db()
    monkeypatch.setattr("nonebot_plugin_parser.config.pconfig.parser_rcache_enabled", False)

    seen = {"sent": [], "reactions": [], "failures": [], "parses": 0}

    class _FakeUniMessage:
        def __init__(self, msg):
            self.msg = msg

        async def send(self):
            seen["sent"].append(self.msg)

    class _FakeParser:
        platform = Platform(name="netease", display_name="网易云")

    async def _fake_parse(*_args):
        seen["parses"] += 1
        raise exc

    async def _fake_reaction(_event, emoji):
        seen["reactions"].append(emoji)

    monkeypatch.setattr(matchers_mod, "UniMessage", _FakeUniMessage)
    monkeypatch.setattr(matchers_mod, "get_parser", lambda keyword: _FakeParser())
    monkeypatch.setattr(matchers_mod, "parse_with_retry", _fake_parse)
    monkeypatch.setattr(matchers_mod, "get_renderer", lambda name: _StubRenderer([_FlakyMessage()]))
    monkeypatch.setattr(matchers_mod, "record_failure", lambda *a, **k: seen["failures"].append((a, k)))
    monkeypatch.setattr("nonebot_plugin_parser.helper.UniHelper.message_reaction", _fake_reaction)
    return matchers_mod, seen


async def _run_handler(session=_MockSession(), state=None):
    from nonebot.matcher import current_event

    from nonebot_plugin_parser.matchers import parser_handler

    sr = _search_result("music.163.com", "https://music.163.com/song?id=123456", r"music\.163\.com/song\?id=\d+")
    token = current_event.set(object())
    try:
        await parser_handler(sr, session, state or {})
    finally:
        current_event.reset(token)


async def test_ignore_exception_sends_tip_without_failure(monkeypatch, tmp_path):
    """T-F01-1：文案原样发出一次、done 表情、不记 failure_store、不上抛。"""
    from nonebot_plugin_parser.api import store
    from nonebot_plugin_parser.exception import IgnoreException

    _, seen = await _handler_env(monkeypatch, tmp_path, exc=IgnoreException("未找到该歌曲"))

    await _run_handler()  # 不抛即通过

    assert seen["sent"] == ["未找到该歌曲"]
    assert "done" in seen["reactions"], seen["reactions"]
    assert "fail" not in seen["reactions"], seen["reactions"]
    assert seen["failures"] == [], "语义性结果不是故障，不应进 failure_store"
    _total, rows = await store.list_tasks(10, 0)
    assert rows[0]["status"] == "failed"
    assert rows[0]["error_kind"] == "ignore"
    assert rows[0]["error"] == "未找到该歌曲"


async def test_tip_exception_branch_unchanged(monkeypatch, tmp_path):
    """T-F01-3：TipException 行为不变。"""
    from nonebot_plugin_parser.exception import TipException

    _, seen = await _handler_env(monkeypatch, tmp_path, exc=TipException("该作品已下架"))

    await _run_handler()

    assert seen["sent"] == ["该作品已下架"]
    assert seen["reactions"][-1] == "done"
    assert "fail" not in seen["reactions"]
    assert seen["failures"] == []


async def test_generic_exception_still_recorded_and_raised(monkeypatch, tmp_path):
    """T-F01-3：普通异常仍记 failure（带 source_url）、fail 表情、上抛。"""
    from nonebot_plugin_parser.exception import ParseException

    _, seen = await _handler_env(monkeypatch, tmp_path, exc=ParseException("结构改版"))

    with pytest.raises(ParseException):
        await _run_handler()

    assert seen["sent"] == []
    assert "fail" in seen["reactions"]
    assert "done" not in seen["reactions"]
    assert len(seen["failures"]) == 1
    _args, kwargs = seen["failures"][0]
    assert kwargs["url"] == "music.163.com/song?id=123456"  # 记录键仍是匹配片段
    assert kwargs["source_url"] == "https://music.163.com/song?id=123456", "重试定位用的链接应取消息原文里的绝对 URL"
    assert kwargs["platform"] == "netease"
    assert kwargs["error"].startswith("ParseException")


async def test_api_path_ignore_exception_message_unchanged(monkeypatch):
    """T-F01-4：API 路径对 IgnoreException 的口径不变（内容不可用，不泄露原文）。"""
    from nonebot_plugin_parser.api import store, runner
    from nonebot_plugin_parser.parsers import Platform
    from nonebot_plugin_parser.exception import IgnoreException

    failed: list[tuple] = []

    async def _running(*_a, **_k):
        return True

    async def _failed(task_id, kind, error):
        failed.append((kind, error))

    class _FakeParser:
        platform = Platform(name="netease", display_name="网易云")

    async def _raise(*_a, **_k):
        raise IgnoreException("未找到该歌曲")

    monkeypatch.setattr(store, "set_running_if_queued", _running)
    monkeypatch.setattr(store, "set_failed", _failed)
    monkeypatch.setattr(runner, "parse_with_retry", _raise)

    await runner._run("t" * 22, "https://example.com/x", _FakeParser(), "music.163.com", None)

    assert failed == [("parse_error", "内容不可用")]


async def test_music_select_ignore_exception_shows_tip(monkeypatch):
    """T-F01-2：点歌选择路径同样发提示 + done；候选保留，用户可改选其它序号。"""
    from nonebot.matcher import current_event

    from nonebot_plugin_parser import music_order
    from nonebot_plugin_parser.matchers import music
    from nonebot_plugin_parser.exception import IgnoreException
    from nonebot_plugin_parser.music_search import SearchItem

    sent: list[str] = []
    reactions: list[str] = []
    rendered: list = []

    class _FakeUniMessage:
        def __init__(self, msg):
            self.msg = msg

        async def send(self):
            sent.append(self.msg)

    class _FakeMusicParser:
        async def _parse_by_song_id(self, *_a, **_k):
            raise IgnoreException("未找到该歌曲")

    class _FakeMatcher:
        stopped = False

        def stop_propagation(self):
            self.stopped = True

    class _FakeEvent:
        def get_plaintext(self):
            return "par1"

    async def _fake_reaction(_event, emoji):
        reactions.append(emoji)

    async def _fake_send(result):
        rendered.append(result)

    monkeypatch.setattr(music, "UniMessage", _FakeUniMessage)
    monkeypatch.setattr(music, "_get_music_parser", lambda platform: _FakeMusicParser())
    monkeypatch.setattr("nonebot_plugin_parser.helper.UniHelper.message_reaction", _fake_reaction)
    monkeypatch.setattr("nonebot_plugin_parser.matchers._send_parse_result", _fake_send)
    music_order.ORDER_STORE.save(
        "88888",
        "semantic-tip-group",
        [SearchItem(platform="netease", song_id="1", name="歌", artist="手")],
        "歌",
    )
    matcher = _FakeMatcher()
    remaining = None

    token = current_event.set(_FakeEvent())
    try:
        await music._music_select(matcher, _MockSession())  # 不抛即通过
        remaining = music_order.ORDER_STORE.get("88888", "semantic-tip-group")
    finally:
        current_event.reset(token)
        music_order.ORDER_STORE.clear_all()

    assert sent == ["未找到该歌曲"]
    assert reactions[-1] == "done"
    assert "fail" not in reactions
    assert matcher.stopped, "候选已被消费，应阻断后续 matcher"
    assert rendered == []
    assert remaining is not None, "候选应保留供改选"


async def test_music_select_generic_exception_unchanged(monkeypatch):
    """普通异常仍是「解析失败,请稍后重试」+ fail 表情（不被新分支吞掉）。"""
    from nonebot.matcher import current_event

    from nonebot_plugin_parser import music_order
    from nonebot_plugin_parser.matchers import music
    from nonebot_plugin_parser.music_search import SearchItem

    sent: list[str] = []
    reactions: list[str] = []

    class _FakeUniMessage:
        def __init__(self, msg):
            self.msg = msg

        async def send(self):
            sent.append(self.msg)

    class _FakeMusicParser:
        async def _parse_by_song_id(self, *_a, **_k):
            raise RuntimeError("boom")

    class _FakeMatcher:
        def stop_propagation(self):
            pass

    class _FakeEvent:
        def get_plaintext(self):
            return "par1"

    async def _fake_reaction(_event, emoji):
        reactions.append(emoji)

    monkeypatch.setattr(music, "UniMessage", _FakeUniMessage)
    monkeypatch.setattr(music, "_get_music_parser", lambda platform: _FakeMusicParser())
    monkeypatch.setattr("nonebot_plugin_parser.helper.UniHelper.message_reaction", _fake_reaction)
    music_order.ORDER_STORE.save(
        "88888",
        "semantic-tip-group",
        [SearchItem(platform="netease", song_id="1", name="歌", artist="手")],
        "歌",
    )
    token = current_event.set(_FakeEvent())
    try:
        await music._music_select(_FakeMatcher(), _MockSession())
    finally:
        current_event.reset(token)
        music_order.ORDER_STORE.clear_all()

    assert sent == ["解析失败,请稍后重试"]
    assert reactions[-1] == "fail"


async def test_acfun_duration_limit_carries_user_facing_text(monkeypatch):
    """解析期抛出的 IgnoreException 会原样发给用户：时长超限必须带可读文案，而不是默认的「可忽略异常」。"""
    from nonebot_plugin_parser.parsers import AcfunParser
    from nonebot_plugin_parser.exception import IgnoreException

    parser = AcfunParser()

    async def _long_video(url):
        return SimpleNamespace(duration=10**6, name="up", avatar_url="https://example.com/a.png")

    monkeypatch.setattr(parser, "parse_video_info", _long_video)

    with pytest.raises(IgnoreException) as info:
        await parser._handlers["acfun.cn"](
            parser, re.search(r"(?:ac=|/ac)(?P<acid>\d+)", "https://www.acfun.cn/v/ac123")
        )

    assert "视频时长" in info.value.message
    assert info.value.message != "可忽略异常"
