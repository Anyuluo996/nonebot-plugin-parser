"""结果缓存跳过短时效内容（直播等）。

背景（2026-12 审计）：进程内 ``_RESULT_CACHE`` 的读写都没有 keyword 判定，
``rcache_skip_keywords`` 只在跨机缓存路径生效。直播结果渲染后 ``is_cache_valid()``
为真，同一直播间链接在缓存期内一直重放首帧卡片。B 站直播分享常是
``b23.tv/<房间号>``，入口 keyword 是 ``b23.tv``，所以写入侧必须按**最终执行的**
handler keyword（``ParseResult.resolved_keyword``）判定。

nonebot_plugin_parser.* 的 import 放测试函数内部（conftest 的 session fixture 先完成
插件加载）。
"""

import re
from typing import ClassVar

import pytest


class _MockScene:
    is_private = False
    id = "cache-skip-group"


class _MockUser:
    id = "88888"


class _MockSession:
    scene = _MockScene()
    scope = "qq"
    scene_path = "cache-skip-test-group"
    user = _MockUser()


class _OkMessage:
    async def send(self):
        pass


class _StubRenderer:
    async def render_messages(self, result):
        yield _OkMessage()


def _fake_result(render_image=None, **extra):
    """可缓存的结果：``is_cache_valid()`` 要求渲染图真实存在，故 ``render_image`` 必须传已落盘的文件。"""
    from nonebot_plugin_parser.parsers import Author, Platform, ParseResult

    fields = {
        "platform": Platform(name="bilibili", display_name="哔哩哔哩"),
        "author": Author(name="test"),
        "title": "t",
        "url": "https://example.com",
        "contents": [],
        "graphics": [],
        "render_image": render_image,
    }
    fields.update(extra)
    return ParseResult(**fields)


def _render_file(tmp_path):
    render = tmp_path / "render.png"
    render.write_bytes(b"png")
    return render


def _lkey(key: str) -> tuple:
    """本地结果缓存键：测试会话均为私聊/默认群画像，归一为 ``()``。"""
    return (key, ())


def _live_search_result(text="https://live.bilibili.com/21452505", keyword="live.bili"):
    from nonebot_plugin_parser.matchers.rule import SearchResult

    return SearchResult(text=text, keyword=keyword, searched=re.search(r"live\.bilibili\.com/\d+", text))


def _short_link_search_result(text="https://b23.tv/S9DodEM"):
    from nonebot_plugin_parser.matchers.rule import SearchResult

    return SearchResult(text=text, keyword="b23.tv", searched=re.search(r"b23\.tv/[A-Za-z\d]+", text))


async def _handler_env(monkeypatch, tmp_path, *, parse):
    """成功发送路径的桩；返回 (matchers 模块, 观测字典)。"""
    from nonebot_plugin_parser import matchers as matchers_mod
    from nonebot_plugin_parser.api import chat, store
    from nonebot_plugin_parser.parsers import Platform

    monkeypatch.setattr(store, "_DB_PATH", tmp_path / "chat_tasks.db")
    monkeypatch.setattr(chat, "_recording_enabled", False)  # 只关心缓存，不需要聊天行
    monkeypatch.setattr("nonebot_plugin_parser.config.pconfig.parser_rcache_enabled", False)

    seen = {"parses": 0, "replay_probes": 0, "seeds": []}

    class _FakeParser:
        platform = Platform(name="bilibili", display_name="哔哩哔哩")

    async def _fake_parse(*_args):
        seen["parses"] += 1
        return parse(_render_file(tmp_path))

    async def _fake_reaction(*_args, **_kwargs):
        return None

    async def _fake_replay(*_args, **_kwargs):
        seen["replay_probes"] += 1
        return None

    async def _fake_seed(result, raw_url, keyword, chat_task_id, profile=()):
        seen["seeds"].append(keyword)

    monkeypatch.setattr(matchers_mod, "get_parser", lambda keyword: _FakeParser())
    monkeypatch.setattr(matchers_mod, "parse_with_retry", _fake_parse)
    monkeypatch.setattr(matchers_mod, "get_renderer", lambda name: _StubRenderer())
    monkeypatch.setattr("nonebot_plugin_parser.helper.UniHelper.message_reaction", _fake_reaction)
    monkeypatch.setattr("nonebot_plugin_parser.matchers.rcache_link.try_replay", _fake_replay)
    monkeypatch.setattr("nonebot_plugin_parser.matchers.rcache_link.seed_from_result", _fake_seed)
    return matchers_mod, seen


async def _run(sr, state=None):
    from nonebot.matcher import current_event

    from nonebot_plugin_parser.matchers import parser_handler

    token = current_event.set(object())
    try:
        await parser_handler(sr, _MockSession(), state or {})
    finally:
        current_event.reset(token)


async def test_base_parser_parse_records_final_keyword():
    """``BaseParser.parse()`` 记下最终执行的 handler keyword；嵌套转发以最内层为准。"""
    from nonebot_plugin_parser.parsers import Platform, BaseParser, handle

    class _Stub(BaseParser):
        _abstract_parser = True

        platform: ClassVar[Platform] = Platform(name="stub-cache-skip", display_name="测试")

        def _result(self):
            return self.result(title="t", contents=[], graphics=[])

        @handle("stub.outer", r"stub\.outer/\d+")
        async def _outer(self, searched):
            return await self.parse("stub.inner", re.search(r"stub\.inner/\d+", "stub.inner/7"))

        @handle("stub.inner", r"stub\.inner/\d+")
        async def _inner(self, searched):
            return self._result()

    parser = _Stub()
    outer = await parser.parse("stub.outer", re.search(r"stub\.outer/\d+", "stub.outer/1"))
    inner = await parser.parse("stub.inner", re.search(r"stub\.inner/\d+", "stub.inner/2"))

    assert outer.resolved_keyword == "stub.inner", "嵌套调用应记下最内层实际执行的 keyword"
    assert inner.resolved_keyword == "stub.inner"
    assert _fake_result().resolved_keyword is None, "未经 parse() 的结果保持 None"


async def test_live_keyword_never_reads_or_writes_local_cache(monkeypatch, tmp_path):
    """T-F03-1：入口 keyword 是直播类时不读缓存、不探测跨机重放、不写缓存。"""
    matchers_mod, seen = await _handler_env(monkeypatch, tmp_path, parse=_fake_result)
    sr = _live_search_result()
    cache_key = sr.searched.group(0)
    matchers_mod._RESULT_CACHE.pop(_lkey(cache_key), None)
    try:
        await _run(sr)

        assert seen["parses"] == 1, "直播链接必须回源解析"
        assert seen["replay_probes"] == 0, "入口 keyword 已判定短时效，不必再探测跨机缓存"
        # 种跨机缓存的调用拿到的是最终 keyword，真实实现据此直接跳过（见下方短链用例）
        assert seen["seeds"] == ["live.bili"]
        assert _lkey(cache_key) not in matchers_mod._RESULT_CACHE, "直播结果不应留在本地缓存"
    finally:
        matchers_mod._RESULT_CACHE.pop(_lkey(cache_key), None)


async def test_prepopulated_live_entry_is_not_replayed(monkeypatch, tmp_path):
    """改造前残留在内存里的直播条目（重启前）也不会被读取重放。"""
    matchers_mod, seen = await _handler_env(monkeypatch, tmp_path, parse=_fake_result)
    sr = _live_search_result(text="https://live.bilibili.com/21452506")
    cache_key = sr.searched.group(0)
    stale = _fake_result(title="首帧卡片")
    matchers_mod._RESULT_CACHE[_lkey(cache_key)] = stale
    try:
        await _run(sr)

        assert seen["parses"] == 1, "命中同键旧条目也必须回源解析，而不是重放首帧卡片"
        assert matchers_mod._RESULT_CACHE[_lkey(cache_key)] is stale, "跳过路径不碰缓存（旧条目随 LRU 淘汰）"
    finally:
        matchers_mod._RESULT_CACHE.pop(_lkey(cache_key), None)


async def test_short_link_resolving_to_live_is_not_cached(monkeypatch, tmp_path):
    """T-F03-2：入口 keyword 是 b23.tv，但最终 handler 是 live.bili —— 按最终 keyword 跳过写入。"""
    matchers_mod, seen = await _handler_env(
        monkeypatch, tmp_path, parse=lambda render: _fake_result(render, resolved_keyword="live.bili")
    )
    sr = _short_link_search_result()
    cache_key = sr.searched.group(0)
    try:
        await _run(sr)

        assert seen["parses"] == 1
        assert _lkey(cache_key) not in matchers_mod._RESULT_CACHE, "b23 短链指向直播时不应留下本地缓存"
        assert seen["seeds"] == ["live.bili"], "种跨机缓存的 skip 判定也应用最终 keyword"
    finally:
        matchers_mod._RESULT_CACHE.pop(_lkey(cache_key), None)


async def test_short_link_resolving_to_video_is_cached(monkeypatch, tmp_path):
    """对照：b23 短链指向普通视频时照常缓存，最终 keyword 正常传递。"""
    matchers_mod, seen = await _handler_env(
        monkeypatch, tmp_path, parse=lambda render: _fake_result(render, resolved_keyword="/BV")
    )
    sr = _short_link_search_result(text="https://b23.tv/abc456")
    cache_key = sr.searched.group(0)
    try:
        await _run(sr)

        assert _lkey(cache_key) in matchers_mod._RESULT_CACHE
        assert seen["seeds"] == ["/BV"]
    finally:
        matchers_mod._RESULT_CACHE.pop(_lkey(cache_key), None)


async def test_result_without_resolved_keyword_falls_back_to_entry_keyword(monkeypatch, tmp_path):
    """未经 parse() 的结果（resolved_keyword 为 None）按入口 keyword 判定，行为与改造前一致。"""
    matchers_mod, seen = await _handler_env(monkeypatch, tmp_path, parse=_fake_result)
    sr = _short_link_search_result()
    cache_key = sr.searched.group(0)
    try:
        await _run(sr)
        assert _lkey(cache_key) in matchers_mod._RESULT_CACHE
        assert seen["seeds"] == ["b23.tv"]
    finally:
        matchers_mod._RESULT_CACHE.pop(_lkey(cache_key), None)


def test_cache_result_honors_keyword_predicate(monkeypatch, tmp_path):
    """``_cache_result`` 的 skip 判定：命中短时效 keyword 不写；不传 keyword 时保持旧语义。"""
    from nonebot_plugin_parser import matchers as matchers_mod

    render = _render_file(tmp_path)
    key = _lkey("https://example.com/skip-predicate")
    matchers_mod._RESULT_CACHE.pop(key, None)
    try:
        matchers_mod._cache_result(key, _fake_result(render), keyword="live.douyin")
        assert key not in matchers_mod._RESULT_CACHE

        matchers_mod._cache_result(key, _fake_result(render), keyword="douyin")
        assert key in matchers_mod._RESULT_CACHE

        matchers_mod._RESULT_CACHE.pop(key, None)
        matchers_mod._cache_result(key, _fake_result(render))
        assert key in matchers_mod._RESULT_CACHE
    finally:
        matchers_mod._RESULT_CACHE.pop(key, None)


def test_skip_result_cache_is_shared_by_both_caches():
    """配置项的统一判定入口：本地与跨机缓存共用同一份 keyword 列表。"""
    from nonebot_plugin_parser.config import pconfig

    assert "live.bili" in pconfig.parser_rcache_skip_keywords
    assert pconfig.skip_result_cache("live.bili") is True
    # 抖音直播两种入口都是短时效: live.douyin.com/<web_rid> 与分享短链落点 webcast.amemv
    assert pconfig.skip_result_cache("live.douyin") is True
    assert pconfig.skip_result_cache("webcast.amemv") is True
    assert pconfig.skip_result_cache("b23.tv") is False
    assert pconfig.skip_result_cache("b23.tv/") is False, "精确匹配，不做子串误伤"


@pytest.mark.parametrize(
    ("resolved", "expected"),
    [(None, "b23.tv"), ("live.bili", "live.bili"), ("", "b23.tv")],
)
def test_resolved_keyword_helper(resolved, expected):
    from nonebot_plugin_parser.matchers import _resolved_keyword

    class _Plain:
        pass

    assert _resolved_keyword(_fake_result(resolved_keyword=resolved), "b23.tv") == expected
    assert _resolved_keyword(_Plain(), "b23.tv") == "b23.tv", "没有该属性的对象（测试桩）也回退入口 keyword"


async def test_api_runner_puts_cache_with_final_keyword(monkeypatch):
    """API 路径写跨机缓存同样按最终 keyword：入口 b23.tv、实际 live.bili 时交给 put 去跳过。"""
    from nonebot_plugin_parser.api import store, rcache, runner, serialize
    from nonebot_plugin_parser.parsers import Platform

    puts: list[tuple] = []

    class _FakeParser:
        platform = Platform(name="bilibili", display_name="哔哩哔哩")

    async def _parse(*_args):
        return _fake_result(resolved_keyword="live.bili")

    async def _build(result, task_id):
        return {}, [], 0, False

    async def _set_result(*_args, **_kwargs):
        return True

    async def _put(url_norm, payload, staged, staged_bytes, task_id, keyword, **kwargs):
        puts.append(keyword)

    monkeypatch.setattr(store, "set_running_if_queued", _set_result)
    monkeypatch.setattr(runner, "parse_with_retry", _parse)
    monkeypatch.setattr(serialize, "build_result", _build)
    monkeypatch.setattr(store, "set_result", _set_result)
    monkeypatch.setattr(rcache, "put", _put)

    await runner._run("t" * 22, "https://b23.tv/s9dodem", _FakeParser(), "b23.tv", None)

    assert puts == ["live.bili"]
