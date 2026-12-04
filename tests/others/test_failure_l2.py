"""验证失败链接的本地记录 + L2（重试状态机）。

failure_store 字段测试 + failure_retry 的状态机测试（不打网络）。
"""

import asyncio
import importlib

import pytest


def _fresh_failure_store(tmp_path):
    import nonebot_plugin_parser.failure_store as fs

    importlib.reload(fs)
    fs._FAILURES_PATH = tmp_path / "parse_failures.json"
    fs._failures = fs._load_or_initialize()
    return fs


def _exhaust(fs, url: str, platform: str = "nga", retries: int = 3) -> None:
    """把一条记录推进到「重试耗尽」。"""
    fs.record_failure(url, platform, "ParseException: boom")
    for _ in range(retries):
        fs.mark_retried(url, "ParseException: boom")


# ── failure_store 状态机 ──────────────────────────────────────────


def test_record_failure_initializes_retry_state(tmp_path):
    """新增记录含 retries=0, closed=False, source_url 缺省为 url 本身"""
    fs = _fresh_failure_store(tmp_path)
    fs.record_failure("u1", "nga", "err")
    rec = fs.get_failures()[0]
    assert rec["retries"] == 0
    assert rec["closed"] is False
    assert rec["source_url"] == "u1"


def test_record_failure_resets_retries_on_user_retry(tmp_path):
    """同 URL 再次失败（用户重新触发）→ 重置 retries/closed"""
    fs = _fresh_failure_store(tmp_path)
    fs.record_failure("u1", "nga", "e1")
    fs.mark_retried("u1", "e2")
    fs.mark_closed("u1")
    assert fs.get_failures()[0]["retries"] == 1
    assert fs.get_failures()[0]["closed"] is True

    fs.record_failure("u1", "nga", "e3")  # 用户又触发了一次
    rec = fs.get_failures()[0]
    assert rec["retries"] == 0
    assert rec["closed"] is False
    assert rec["count"] == 2


def test_get_retryable_failures_filters(tmp_path):
    """只返回 retries<max 且未终结的记录"""
    fs = _fresh_failure_store(tmp_path)
    fs.record_failure("ok", "p1", "e")  # retries=0 closed=False
    fs.record_failure("done", "p2", "e")
    fs.mark_retried("done", "e")
    fs.mark_retried("done", "e")
    fs.mark_retried("done", "e")  # retries=3
    fs.record_failure("closed", "p3", "e")
    fs.mark_closed("closed")

    pending = fs.get_retryable_failures(max_retries=3)
    urls = {r["url"] for r in pending}
    assert urls == {"ok"}
    assert "done" not in urls  # retries=3 已达上限
    assert "closed" not in urls  # 已终结


def test_mark_retried_increments(tmp_path):
    fs = _fresh_failure_store(tmp_path)
    fs.record_failure("u1", "p1", "e1")
    fs.mark_retried("u1", "e2")
    fs.mark_retried("u1", "e3")
    rec = fs.get_failures()[0]
    assert rec["retries"] == 2
    assert rec["error"] == "e3"


def test_mark_success_deletes(tmp_path):
    fs = _fresh_failure_store(tmp_path)
    fs.record_failure("u1", "p1", "e1")
    fs.mark_success("u1")
    assert fs.get_failures() == []


def test_mark_closed_persists(tmp_path):
    fs = _fresh_failure_store(tmp_path)
    fs.record_failure("u1", "p1", "e1")
    fs.mark_closed("u1")
    # reload 验证持久化
    fs2 = _fresh_failure_store(tmp_path)
    assert fs2.get_failures()[0]["closed"] is True
    assert fs2.get_retryable_failures(3) == []


def test_record_failure_stores_source_url(tmp_path):
    """source_url 未传时用 url 本身；传了则覆盖；之后只命中片段时保留已记下的绝对链接。"""
    fs = _fresh_failure_store(tmp_path)
    fs.record_failure("BV1xx411c7mD", "bilibili", "e1")
    assert fs.get_failures()[0]["source_url"] == "BV1xx411c7mD"

    fs.record_failure("BV1xx411c7mD", "bilibili", "e2", source_url="https://www.bilibili.com/video/BV1xx411c7mD")
    assert fs.get_failures()[0]["source_url"] == "https://www.bilibili.com/video/BV1xx411c7mD"

    # 用户重新触发 = 新一轮重试：重试计数清零，链接保留之前记下的绝对 URL
    fs.record_failure("BV1xx411c7mD", "bilibili", "e3")
    rec = fs.get_failures()[0]
    assert rec["source_url"] == "https://www.bilibili.com/video/BV1xx411c7mD"
    assert rec["retries"] == 0
    assert rec["count"] == 3


def test_legacy_report_fields_migrated_on_load(tmp_path):
    """上报功能删除前落盘的记录（reported / report_url / report_attempts）：读盘时换成新字段。"""
    import json

    import nonebot_plugin_parser.failure_store as fs

    legacy = {
        "closed-one": {
            "url": "closed-one",
            "platform": "nga",
            "error": "e",
            "count": 1,
            "retries": 1,
            "reported": True,
            "report_url": "https://b23.tv/abc",
            "report_attempts": 3,
        },
        "open-one": {
            "url": "open-one",
            "platform": "nga",
            "error": "e",
            "count": 1,
            "retries": 1,
            "reported": False,
            "report_url": "open-one",
            "report_attempts": 0,
        },
    }
    (tmp_path / "parse_failures.json").write_text(json.dumps(legacy), encoding="utf-8")

    importlib.reload(fs)
    fs._FAILURES_PATH = tmp_path / "parse_failures.json"
    fs._failures = fs._load_or_initialize()

    rec = fs._failures["closed-one"]
    assert rec["closed"] is True
    assert rec["source_url"] == "https://b23.tv/abc"
    assert not {"reported", "report_url", "report_attempts"} & rec.keys(), "旧字段应被移除"
    assert fs._failures["open-one"]["closed"] is False
    assert [r["url"] for r in fs.get_retryable_failures(3)] == ["open-one"], "已终结的旧记录不应重新变成可重试"

    # 之后再落盘的已是新字段名
    fs.mark_retried("open-one", "e2")
    on_disk = json.loads(fs._FAILURES_PATH.read_text(encoding="utf-8"))
    assert "reported" not in on_disk["open-one"]
    assert on_disk["open-one"]["source_url"] == "open-one"


def test_extract_source_url():
    """L2 定位 parser 用的链接取消息原文里覆盖命中片段的绝对 URL；取不到回退命中片段。"""
    import re

    from nonebot_plugin_parser.failure_store import extract_source_url

    # 命中片段不带 scheme，但被原文里的绝对 URL 覆盖
    text = "看看这个 https://www.bilibili.com/video/BV1xx411c7mD?p=1 很好看"
    searched = re.search(r"bilibili\.com/video/(BV[0-9A-Za-z]{10})", text)
    assert extract_source_url(searched) == "https://www.bilibili.com/video/BV1xx411c7mD?p=1"

    # 消息含两个 URL、命中在第二个：取第二个
    text = "https://b23.tv/abc123 对比 https://v.douyin.com/AbC_12x/ 这个"
    searched = re.search(r"v\.douyin\.com/[A-Za-z0-9_\-]+", text)
    assert extract_source_url(searched) == "https://v.douyin.com/AbC_12x/"

    # 中文标点截断：URL 末尾的，。不带上
    text = "https://b23.tv/abc123，快看"
    searched = re.search(r"b23\.tv/[A-Za-z\d]+", text)
    assert extract_source_url(searched) == "https://b23.tv/abc123"

    # 裸 ID / 分享文案：没有绝对 URL，回退命中片段
    for text, pattern in [
        ("BV1xx411c7mD", r"BV[0-9A-Za-z]{10}"),
        ("favlist?fid=1", r"favlist\?fid=\d+"),
        ("《长夜余火》精彩片段免费好剧，尽在红果", r"《[^》]+》[^\n]*?免费好剧，尽在红果"),
    ]:
        searched = re.search(pattern, text)
        assert extract_source_url(searched) == searched.group(0)


# ── L2：failure_retry 重试 ────────────────────────────────────────


class _StubFailingParser:
    def search_url(self, url):
        import re

        return "test", re.search(r"example|BV[0-9A-Za-z]{10}", url)

    async def parse(self, keyword, searched):
        raise RuntimeError("still broken")


@pytest.fixture
def retry_env(monkeypatch, tmp_path):
    """全新 store；返回 (failure_retry 模块, failure_store 模块)。"""
    from nonebot_plugin_parser import failure_retry as fr
    from nonebot_plugin_parser.config import Config

    monkeypatch.setattr(Config, "failure_retry_max", property(lambda self: 3))
    return fr, _fresh_failure_store(tmp_path)


@pytest.mark.asyncio
async def test_retry_exhausted_record_stays_locally_but_is_not_retried(monkeypatch, retry_env):
    """重试耗尽：记录留在本地供排查，但不再出现在待重试列表，也不被标成终结。"""
    fr, fs = retry_env
    fs.record_failure("https://example.com/x", "test", "initial err")
    monkeypatch.setattr(fr, "_find_parser_for_url", lambda url: _StubFailingParser())

    for _ in range(3):
        for record in fs.get_retryable_failures(3):
            await fr._retry_one(record)

    rec = fs.get_failures()[0]
    assert rec["retries"] == 3
    assert rec["closed"] is False
    assert rec["error"] == "RuntimeError: still broken"
    assert fs.get_retryable_failures(3) == []


@pytest.mark.asyncio
async def test_run_failure_retry_gives_up_after_max(monkeypatch, retry_env):
    """定时入口跑满上限轮次后不再调用 parser（不会无限重试）。"""
    fr, fs = retry_env
    from nonebot_plugin_parser.config import Config

    monkeypatch.setattr(Config, "failure_retry_enabled", property(lambda self: True))
    fs.record_failure("https://example.com/x", "test", "initial err")
    attempts: list[str] = []

    class _Parser(_StubFailingParser):
        async def parse(self, keyword, searched):
            attempts.append(keyword)
            raise RuntimeError("still broken")

    monkeypatch.setattr(fr, "_find_parser_for_url", lambda url: _Parser())
    for _ in range(5):
        await fr.run_failure_retry()

    assert len(attempts) == 3
    assert fs.get_failures()[0]["retries"] == 3


@pytest.mark.asyncio
async def test_retry_one_uses_source_url_to_locate_parser(monkeypatch, retry_env):
    """url 是不含域名的匹配片段时，用 source_url（消息原文里的绝对 URL）定位 parser。"""
    fr, fs = retry_env
    fs.record_failure("favlist?fid=1", "bilibili", "err", source_url="https://www.bilibili.com/video/BV1xx411c7mD")
    looked: list[str] = []
    located = []

    class _Parser(_StubFailingParser):
        def search_url(self, url):
            located.append(url)
            import re

            return "/favlist", re.search(r"favlist\?fid=\d+", url)

    def _find(url):
        looked.append(url)
        return _Parser() if "bilibili.com" in url else None

    monkeypatch.setattr(fr, "_find_parser_for_url", _find)
    assert fr._locate(fs.get_failures()[0]) is not None
    assert looked == ["https://www.bilibili.com/video/BV1xx411c7mD"], "应先试绝对链接"
    assert located == ["https://www.bilibili.com/video/BV1xx411c7mD"]


@pytest.mark.asyncio
async def test_retry_one_falls_back_to_record_url(monkeypatch, retry_env):
    """source_url 定位不到时回退原 url（裸 BV 号等两者相同的场景）。"""
    fr, fs = retry_env
    fs.record_failure("BV1xx411c7mD", "bilibili", "err")

    def _find(url):
        return _StubFailingParser() if url == "BV1xx411c7mD" else None

    monkeypatch.setattr(fr, "_find_parser_for_url", _find)
    assert fr._locate({"url": "BV1xx411c7mD", "source_url": "https://example.com/nope"}) is not None
    # 两者相同只查一次
    assert fr._lookup_urls({"url": "a", "source_url": "a"}) == ["a"]


# ── 回归：失败重试计数不应双倍递增（修复 #1.1）──────────────────────


@pytest.mark.asyncio
async def test_retry_one_failure_increments_retries_by_one(monkeypatch, tmp_path):
    """单次重试失败后 retries 应 +1，而非 +2（历史 bug：mark_retried 与 _retry_one
    对同一 dict 引用各 +1，导致重试预算被腰斩）。

    修复后 get_retryable_failures 返回浅拷贝，_retry_one 不再手动递增。
    """
    import nonebot_plugin_parser.failure_store as fs

    importlib.reload(fs)
    fs._FAILURES_PATH = tmp_path / "parse_failures.json"
    fs._failures = fs._load_or_initialize()
    fs.record_failure("https://example.com/x", "test", "initial err")

    # 让 _retry_one 内部 wait_for 抛超时（模拟解析失败）
    async def _slow_parse(*a, **kw):
        await asyncio.sleep(100)  # 超过 _PER_RETRY_TIMEOUT=60

    class _FakeParser:
        @staticmethod
        def search_url(url):
            import re

            return ("test", re.search(r"example", url))

        parse = _slow_parse

    monkeypatch.setattr(
        "nonebot_plugin_parser.failure_retry._find_parser_for_url",
        lambda url: _FakeParser(),
    )
    # 缩短超时加速测试
    monkeypatch.setattr("nonebot_plugin_parser.failure_retry._PER_RETRY_TIMEOUT", 0.1)

    from nonebot_plugin_parser import failure_retry

    pending = fs.get_retryable_failures(max_retries=3)
    assert len(pending) == 1
    await failure_retry._retry_one(pending[0])

    # 关键断言：一次失败 retries 应为 1（而非历史的 2）
    rec = fs.get_failures()[0]
    assert rec["retries"] == 1, f"单次失败 retries 应 +1, 实际 {rec['retries']}(历史双倍计数 bug 重现)"
    assert rec["error"].startswith("TimeoutError")


def test_get_retryable_failures_returns_copy(tmp_path):
    """get_retryable_failures 返回浅拷贝，与 _failures 内部对象解耦。"""
    fs = _fresh_failure_store(tmp_path)
    fs.record_failure("u1", "p1", "e1")

    pending = fs.get_retryable_failures(max_retries=3)
    assert pending[0]["url"] == "u1"
    # 修改拷贝不应影响内部 _failures
    pending[0]["retries"] = 999
    assert fs.get_failures()[0]["retries"] == 0
