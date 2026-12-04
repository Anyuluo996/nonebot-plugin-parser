"""同链接并发合并（F04，D5 默认开）。

结果缓存要等到首条消息发送完才写入，窗口内的并发同链接请求原本各自完整解析
并请求上游（-352 / 空 body 风控的触发形态）。合并后跟随者等领头放行，按缓存
命中路径处理。对应 T-F04-1 ~ T-F04-7（画像不同不合并 = T-F03-4 的复用）。

时序控制只用 ``asyncio.Event`` 与 ``asyncio.sleep(0)`` 让步泵（无真实时钟等待）：
跟随者从任务启动到悬挂在 ``asyncio.shield(fut)`` 上只跨固定几个让点，泵固定
轮数即为确定性上界，不赌 wall-clock。

nonebot_plugin_parser.* 的 import 放测试函数内部（conftest 的 session fixture 先完成
插件加载）。
"""

import re
import asyncio

import pytest


class _Scene:
    is_private = False


class _MockSession:
    scene = _Scene()
    scope = "qq"
    scene_path = "coalesce-test-group"
    user_id = "88888"


class _GroupSession:
    """可指定 scene_path 的群会话（画像不同用例用）。"""

    def __init__(self, scene_path: str):
        self.scene = _Scene()
        self.scope = "qq"
        self.scene_path = scene_path
        self.user_id = "88888"


class _OkMessage:
    async def send(self):
        pass


class _StubRenderer:
    """记录收到的 result 对象身份（深拷贝不变量要断言 id 不同）。"""

    def __init__(self, seen: list):
        self._seen = seen

    async def render_messages(self, result):
        self._seen.append(result)
        yield _OkMessage()


def _fake_result(render_image=None, **extra):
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


def _search_result(url="https://example.com/coalesce/1"):
    from nonebot_plugin_parser.matchers.rule import SearchResult

    return SearchResult(text=url, keyword="bili", searched=re.search(r"example\.com/coalesce/\d+", url))


async def _handler_env(monkeypatch, tmp_path, *, parse):
    """成功发送路径的桩；返回 (matchers 模块, 观测字典)。reaction 桩每次让出
    一轮事件循环，让并发任务的启动交错可控。"""
    from nonebot_plugin_parser import matchers as matchers_mod
    from nonebot_plugin_parser.api import chat, store
    from nonebot_plugin_parser.parsers import Platform

    monkeypatch.setattr(store, "_DB_PATH", tmp_path / "chat_tasks.db")
    monkeypatch.setattr(chat, "_recording_enabled", False)
    monkeypatch.setattr("nonebot_plugin_parser.config.pconfig.parser_rcache_enabled", False)

    seen = {"parses": 0, "reactions": 0, "sent": [], "replay_probes": 0}

    class _FakeParser:
        platform = Platform(name="bilibili", display_name="哔哩哔哩")

    async def _fake_parse(*_args):
        seen["parses"] += 1
        return await parse(seen, tmp_path)

    async def _fake_reaction(*_args, **_kwargs):
        await asyncio.sleep(0)  # 让出一次：模拟协议端往返，制造任务交错点
        seen["reactions"] += 1

    async def _fake_replay(*_args, **_kwargs):
        seen["replay_probes"] += 1
        return None

    async def _fake_seed(*_args, **_kwargs):
        return None

    async def _send_and_record(result):
        seen["sent"].append(id(result))

    monkeypatch.setattr(matchers_mod, "get_parser", lambda keyword: _FakeParser())
    monkeypatch.setattr(matchers_mod, "parse_with_retry", _fake_parse)
    monkeypatch.setattr(matchers_mod, "get_renderer", lambda name: _StubRenderer(seen["sent"]))
    monkeypatch.setattr("nonebot_plugin_parser.helper.UniHelper.message_reaction", _fake_reaction)
    monkeypatch.setattr("nonebot_plugin_parser.matchers.rcache_link.try_replay", _fake_replay)
    monkeypatch.setattr("nonebot_plugin_parser.matchers.rcache_link.seed_from_result", _fake_seed)
    return matchers_mod, seen


async def _run(sr, session=None):
    from nonebot.matcher import current_event

    from nonebot_plugin_parser.matchers import parser_handler

    token = current_event.set(object())
    try:
        await parser_handler(sr, session or _MockSession(), {})
    finally:
        current_event.reset(token)


async def _pump(rounds: int):
    """让步泵：固定轮数 ``asyncio.sleep(0)``，把已就绪任务推到各自悬挂点。"""
    for _ in range(rounds):
        await asyncio.sleep(0)


async def _wait_reactions(seen, count: int):
    while seen["reactions"] < count:  # noqa: ASYNC110 -- 让步泵: 按固定条件推进任务交错, 非定时轮询
        await asyncio.sleep(0)


def _render(tmp_path):
    render = tmp_path / "render.png"
    render.write_bytes(b"png")
    return render


def _coalesce_on(monkeypatch, value: bool):
    from nonebot_plugin_parser.config import pconfig

    monkeypatch.setattr(pconfig, "parser_parse_coalesce", value)


@pytest.fixture
def coalesce_env(tmp_path, monkeypatch):
    from nonebot_plugin_parser import matchers as matchers_mod

    matchers_mod.clear_result_cache()
    yield
    matchers_mod.clear_result_cache()
    matchers_mod._INFLIGHT.clear()


async def test_five_concurrent_sessions_parse_once(coalesce_env, monkeypatch, tmp_path):
    """T-F04-1：5 个会话并发同一链接，解析函数只被调用 1 次，5 个都拿到结果。"""
    gate = asyncio.Event()

    async def _parse(seen, tmp_path_):
        await gate.wait()  # 领头卡在解析段，制造合并窗口
        return _fake_result(_render(tmp_path_))

    matchers_mod, seen = await _handler_env(monkeypatch, tmp_path, parse=_parse)
    sr = _search_result()
    tasks = [asyncio.create_task(_run(sr)) for _ in range(5)]

    # 全部 handler 通过表情回应让点（领头已注册 future），再泵几轮让跟随者
    # 悬挂在 shield 上 —— 之后才放行，杜绝「领头先完成、跟随者走缓存读取」的歧义
    await _wait_reactions(seen, 5)
    await _pump(10)
    assert seen["parses"] == 1, "只有领头进解析"
    assert len(matchers_mod._INFLIGHT) == 1, "领头已登记, 跟随者尚未消费"

    gate.set()
    await asyncio.gather(*tasks)

    assert seen["parses"] == 1
    assert len(seen["sent"]) == 5, "5 个会话都发出结果"
    assert seen["replay_probes"] == 1, "跟随者按缓存命中路径处理, 不探测跨机重放"
    assert not matchers_mod._INFLIGHT, "T-F04-7: 结束后 _INFLIGHT 为空"


async def test_leader_failure_never_hangs_followers(coalesce_env, monkeypatch, tmp_path):
    """T-F04-2：领头抛异常 → future 以 None 结束，跟随者转而自行解析（不变量 1）。"""
    gate = asyncio.Event()

    async def _parse(seen, tmp_path_):
        if seen["parses"] == 1:
            await gate.wait()
            raise RuntimeError("leader boom")
        return _fake_result(_render(tmp_path_))

    matchers_mod, seen = await _handler_env(monkeypatch, tmp_path, parse=_parse)
    sr = _search_result()
    leader = asyncio.create_task(_run(sr))
    follower = asyncio.create_task(_run(sr))

    await _wait_reactions(seen, 2)
    await _pump(10)
    assert seen["parses"] == 1

    gate.set()
    results = await asyncio.wait_for(asyncio.gather(leader, follower, return_exceptions=True), timeout=10)

    assert isinstance(results[0], RuntimeError), "领头异常上抛（现状行为不变）"
    assert results[1] is None, "跟随者不受领头上抛影响"
    assert seen["parses"] == 2, "跟随者拿 None 后自行解析"
    assert not matchers_mod._INFLIGHT, "异常路径条目被 finally 摘除（T-F04-7）"


async def test_leader_cancellation_never_hangs_followers(coalesce_env, monkeypatch, tmp_path):
    """T-F04-3：领头被取消 → 跟随者自行解析，无悬挂（不变量 1）。"""
    gate = asyncio.Event()

    async def _parse(seen, tmp_path_):
        if seen["parses"] == 1:
            await gate.wait()  # 领头 parked 时被外部 cancel
        return _fake_result(_render(tmp_path_))

    matchers_mod, seen = await _handler_env(monkeypatch, tmp_path, parse=_parse)
    sr = _search_result()
    leader = asyncio.create_task(_run(sr))
    follower = asyncio.create_task(_run(sr))

    await _wait_reactions(seen, 2)
    await _pump(10)
    assert seen["parses"] == 1

    leader.cancel()
    await asyncio.wait_for(asyncio.gather(leader, follower, return_exceptions=True), timeout=10)

    assert seen["parses"] == 2, "跟随者转而自行解析"
    assert not matchers_mod._INFLIGHT


async def test_follower_cancellation_does_not_affect_leader(coalesce_env, monkeypatch, tmp_path):
    """T-F04-4：跟随者被取消不影响领头（asyncio.shield）。"""
    gate = asyncio.Event()

    async def _parse(seen, tmp_path_):
        await gate.wait()
        return _fake_result(_render(tmp_path_))

    matchers_mod, seen = await _handler_env(monkeypatch, tmp_path, parse=_parse)
    sr = _search_result()
    leader = asyncio.create_task(_run(sr))
    follower = asyncio.create_task(_run(sr))

    await _wait_reactions(seen, 2)
    await _pump(10)
    assert seen["parses"] == 1

    follower.cancel()
    gate.set()
    results = await asyncio.wait_for(asyncio.gather(leader, follower, return_exceptions=True), timeout=10)

    assert results[0] is None, "领头正常完成"
    assert isinstance(results[1], asyncio.CancelledError)
    assert seen["parses"] == 1, "领头不被跟随者取消打断"
    assert not matchers_mod._INFLIGHT


async def test_followers_get_deep_copies(coalesce_env, monkeypatch, tmp_path):
    """T-F04-5：跟随者与领头快照 id() 不同；渲染段改写 graphics 不串内容（不变量 2）。"""
    gate = asyncio.Event()
    render = _render(tmp_path)

    async def _parse(seen, tmp_path_):
        await gate.wait()
        return _fake_result(render, graphics=["g1", "g2"])

    matchers_mod, seen = await _handler_env(monkeypatch, tmp_path, parse=_parse)

    received: list = []

    class _MutatingRenderer:
        """模拟 HtmlRenderer.render_contents 临时改写 result.graphics（用后复原）。"""

        async def render_messages(self, result):
            received.append(result)
            result.graphics.append("mutated")
            yield _OkMessage()
            result.graphics.pop()  # 临时改写, 发送完复原（与真实渲染器一致）

    monkeypatch.setattr(matchers_mod, "get_renderer", lambda name: _MutatingRenderer())

    sr = _search_result()
    tasks = [asyncio.create_task(_run(sr)) for _ in range(3)]
    await _wait_reactions(seen, 3)
    await _pump(10)
    gate.set()
    await asyncio.gather(*tasks)

    assert seen["parses"] == 1
    ids = {id(r) for r in received}
    assert len(ids) == 3, "三个会话拿到三个独立对象（领头 result 与两个跟随者深拷贝）"
    cached = matchers_mod._RESULT_CACHE[(_search_result().searched.group(0), ())]
    assert cached.graphics == ["g1", "g2"], "渲染段的临时改写不得污染缓存条目"
    assert not matchers_mod._INFLIGHT


async def test_different_profiles_do_not_merge(coalesce_env, monkeypatch, tmp_path):
    """T-F03-4 复用（F04 不变量 3）：画像不同不合并，各自解析。"""
    gate = asyncio.Event()

    async def _parse(seen, tmp_path_):
        await gate.wait()
        return _fake_result(_render(tmp_path_))

    matchers_mod, seen = await _handler_env(monkeypatch, tmp_path, parse=_parse)
    monkeypatch.setattr("nonebot_plugin_parser.douyin_slides_switch._LEGACY_GROUPS", {"qq_slides-group"})
    sr = _search_result()
    t_default = asyncio.create_task(_run(sr, _GroupSession("plain-group")))
    t_slides = asyncio.create_task(_run(sr, _GroupSession("slides-group")))

    await _wait_reactions(seen, 2)
    await _pump(10)
    assert seen["parses"] == 2, "画像不同 → 两个领头各自解析"
    assert len(matchers_mod._INFLIGHT) == 2

    gate.set()
    await asyncio.gather(t_default, t_slides)
    assert len(seen["sent"]) == 2
    assert not matchers_mod._INFLIGHT


async def test_coalesce_off_keeps_current_behavior(coalesce_env, monkeypatch, tmp_path):
    """T-F04-6：开关关闭 → 各自解析（现状行为）。"""
    gate = asyncio.Event()
    _coalesce_on(monkeypatch, False)

    async def _parse(seen, tmp_path_):
        await gate.wait()
        return _fake_result(_render(tmp_path_))

    matchers_mod, seen = await _handler_env(monkeypatch, tmp_path, parse=_parse)
    sr = _search_result()
    tasks = [asyncio.create_task(_run(sr)) for _ in range(5)]

    await _wait_reactions(seen, 5)
    await _pump(10)
    assert seen["parses"] == 5, "不合并: 5 个请求各自解析"
    assert not matchers_mod._INFLIGHT

    gate.set()
    await asyncio.gather(*tasks)
    assert len(seen["sent"]) == 5


async def test_inflight_cleared_after_success(coalesce_env, monkeypatch, tmp_path):
    """T-F04-7（独立复核）：领头成功放行并结算后表清空；不可缓存结果以 None 放行。"""
    gate = asyncio.Event()

    async def _parse(seen, tmp_path_):
        await gate.wait()
        # 直播结果：不可缓存 → 领头 future 以 None 放行（不变量 5），
        # 但首个跟随者拿 None 后自行解析时同样的窗口已关闭（无在途领头）
        return _fake_result(_render(tmp_path_), resolved_keyword="live.bili")

    matchers_mod, seen = await _handler_env(monkeypatch, tmp_path, parse=_parse)
    sr = _search_result()
    leader = asyncio.create_task(_run(sr))
    follower = asyncio.create_task(_run(sr))

    await _wait_reactions(seen, 2)
    await _pump(10)
    assert seen["parses"] == 1

    gate.set()
    await asyncio.wait_for(asyncio.gather(leader, follower), timeout=10)

    assert seen["parses"] == 2, "不可缓存（直播）→ 跟随者走原流程自行解析"
    key = (sr.searched.group(0), ())
    assert key not in matchers_mod._RESULT_CACHE, "直播结果不进本地缓存"
    assert not matchers_mod._INFLIGHT, "T-F04-7: 结束后为空"


async def test_config_defaults_coalesce_enabled():
    """D5：parser_parse_coalesce 默认开。"""
    from nonebot_plugin_parser.config import Config, pconfig

    assert Config.model_fields["parser_parse_coalesce"].default is True
    assert pconfig.parse_coalesce is True
