"""点歌序号选择 ``_music_select`` handler 的单元测试。

该 handler 由 ``@on_message`` 注册, 无消息分发就永远不会执行 —— 此前
tests/others 对「par<序号> 选择点歌结果」这条核心触发路径零覆盖。此处绕过
NoneBot DI, 用 stub 的 matcher / session / event 直接调用 handler 本体,
覆盖: 正常消费候选、序号越界、无候选放行、黑名单放行、非选择指令放行、
TipException 与未知异常三条出错路径。

全局状态纪律 (xdist 下不连累别的用例): ORDER_STORE 用后 clear_all,
current_event 用 token set/reset, 其余全部走 monkeypatch 自动还原。
"""

import pytest


class _FakeUser:
    def __init__(self, uid: str):
        self.id = uid


class _FakeScene:
    def __init__(self, sid: str):
        self.id = sid


class _FakeSession:
    def __init__(self, uid: str = "u1", sid: str = "s1"):
        self.user = _FakeUser(uid)
        self.scene = _FakeScene(sid)


class _FakeEvent:
    def __init__(self, text: str):
        self._text = text

    def get_plaintext(self) -> str:
        return self._text


class _FakeMatcher:
    def __init__(self):
        self.stopped = False

    def stop_propagation(self):
        self.stopped = True


class _FakeUniMessage:
    """替身 UniMessage: 记录 send 文本, finish 抛 FinishedException。"""

    def __init__(self, *segments):
        self.text = "".join(str(s) for s in segments)

    async def send(self):
        RECORDED["sent"].append(self.text)

    async def finish(self):
        from nonebot.exception import FinishedException

        # 与真实 UniMessage.finish 语义对齐: 先发送再结束会话
        RECORDED["sent"].append(self.text)
        raise FinishedException()


# monkeypatch 目标不可哈希共享, 用模块级 dict 承载记录 (每用例在夹具里重置)
RECORDED: dict[str, list] = {}


class _FakeParser:
    def __init__(self, result=None, exc: Exception | None = None):
        self._result = result
        self._exc = exc
        self.calls: list[tuple[str, str]] = []

    async def _parse_by_song_id(self, song_id: str, share_url: str):
        self.calls.append((song_id, share_url))
        if self._exc is not None:
            raise self._exc
        return self._result


@pytest.fixture
def music_env(monkeypatch):
    """一次性搭好 _music_select 的调用环境, 返回 (music 模块, 环境句柄)。"""
    from nonebot_plugin_parser import matchers as matchers_pkg
    from nonebot_plugin_parser.matchers import music

    RECORDED["sent"] = []
    RECORDED["reactions"] = []
    RECORDED["results"] = []

    async def fake_reaction(_event, emoji):
        RECORDED["reactions"].append(emoji)

    async def fake_send_parse_result(result):
        RECORDED["results"].append(result)

    monkeypatch.setattr(matchers_pkg, "safe_reaction", fake_reaction)
    monkeypatch.setattr(matchers_pkg, "_send_parse_result", fake_send_parse_result)
    monkeypatch.setattr(music, "UniMessage", _FakeUniMessage)
    return music


def _seed_candidate(music, platform: str = "netease", count: int = 2):
    """给 u1@s1 塞 count 条候选, 返回 SearchItem 列表。"""
    from nonebot_plugin_parser.music_order import ORDER_STORE
    from nonebot_plugin_parser.music_search import SearchItem

    items = [SearchItem(platform=platform, song_id=str(i), name=f"歌{i}", artist="a") for i in range(count)]  # type: ignore[arg-type]
    ORDER_STORE.save("u1", "s1", items, keyword="kw")
    return items


async def _call(music_env, text: str):
    """设置 current_event 后调用 _music_select, 返回 matcher。"""
    from nonebot.matcher import current_event

    music = music_env
    matcher = _FakeMatcher()
    token = current_event.set(_FakeEvent(text))
    try:
        await music._music_select(matcher, _FakeSession())  # type: ignore[arg-type]
    finally:
        current_event.reset(token)
    return matcher


def teardown_function():
    from nonebot_plugin_parser.music_order import ORDER_STORE

    ORDER_STORE.clear_all()


async def test_music_select_success_consumes_candidate(music_env, monkeypatch):
    """par2 选中候选: 阻断传播, 复用解析流水线, 发送结果并清空候选。"""
    from nonebot_plugin_parser.music_order import ORDER_STORE

    music = music_env
    _seed_candidate(music, count=2)
    fake_parser = _FakeParser(result="parsed-result")
    monkeypatch.setattr(music, "_get_music_parser", lambda _plat: fake_parser)

    matcher = await _call(music_env, "par2")

    assert matcher.stopped is True
    assert RECORDED["reactions"] == ["resolving", "done"]
    assert RECORDED["results"] == ["parsed-result"]
    assert fake_parser.calls == [("1", "https://music.163.com/song/1")]
    # 一次性消费: 候选被清空
    assert ORDER_STORE.get("u1", "s1") is None


async def test_music_select_out_of_range_finishes_with_hint(music_env, monkeypatch):
    """序号越界: 提示重选, FinishedException 结束, 候选保留不清空。"""
    from nonebot.exception import FinishedException

    from nonebot_plugin_parser.music_order import ORDER_STORE

    music = music_env
    _seed_candidate(music, count=2)
    fake_parser = _FakeParser(result="should-not-be-used")
    monkeypatch.setattr(music, "_get_music_parser", lambda _plat: fake_parser)

    with pytest.raises(FinishedException):
        await _call(music_env, "par99")

    assert RECORDED["sent"] == ["序号超出范围,请重新选择"]
    assert ORDER_STORE.get("u1", "s1") is not None  # 未消费
    assert RECORDED["results"] == []


async def test_music_select_no_candidate_passes_through(music_env):
    """无点歌候选: 不阻断, 让消息继续流向 force-parse。"""
    matcher = await _call(music_env, "par1")
    assert matcher.stopped is False
    assert RECORDED["results"] == []


async def test_music_select_blacklisted_passes_through(music_env, monkeypatch):
    """黑名单用户: 不响应点歌选择, 放行给后续 matcher。"""
    from nonebot_plugin_parser.matchers import auth

    music = music_env
    _seed_candidate(music)
    monkeypatch.setattr(auth, "is_blacklisted", lambda _uid: True)

    matcher = await _call(music_env, "par1")

    assert matcher.stopped is False
    assert RECORDED["results"] == []


async def test_music_select_non_selection_text_passes_through(music_env):
    """非选择指令形态: 直接放行。"""
    matcher = await _call(music_env, "随便聊聊天")
    assert matcher.stopped is False


async def test_music_select_tip_exception_sends_hint_and_done(music_env, monkeypatch):
    """解析抛 TipException: 发送业务提示, 表情 done, 不上抛。"""
    from nonebot_plugin_parser.exception import TipException

    music = music_env
    _seed_candidate(music)
    fake_parser = _FakeParser(exc=TipException("未找到该歌曲"))
    monkeypatch.setattr(music, "_get_music_parser", lambda _plat: fake_parser)

    matcher = await _call(music_env, "par1")

    assert matcher.stopped is True
    assert RECORDED["sent"] == ["未找到该歌曲"]
    assert RECORDED["reactions"] == ["resolving", "done"]


async def test_music_select_unknown_exception_sends_fail(music_env, monkeypatch):
    """未知异常: 发送兜底提示, 表情 fail, 不上抛。"""
    music = music_env
    _seed_candidate(music)
    fake_parser = _FakeParser(exc=RuntimeError("boom"))
    monkeypatch.setattr(music, "_get_music_parser", lambda _plat: fake_parser)

    matcher = await _call(music_env, "par1")

    assert matcher.stopped is True
    assert RECORDED["sent"] == ["解析失败,请稍后重试"]
    assert RECORDED["reactions"] == ["resolving", "fail"]
