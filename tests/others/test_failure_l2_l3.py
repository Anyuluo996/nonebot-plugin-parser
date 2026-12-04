"""验证 L2(重试状态机) + L3(上报状态机)。

failure_store 扩展字段测试 + failure_reporter / failure_retry 的状态机测试
（HTTP 一律打桩，不碰网络）。真实的客户端-服务端契约见
``test_failure_report_contract.py``。
"""

from typing import ClassVar

import pytest


def _fresh_failure_store(tmp_path):
    import importlib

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


# ── L2: failure_store 状态机 ──────────────────────────────────────


def test_record_failure_initializes_retries_reported(tmp_path):
    """新增记录含 retries=0, reported=False, report_attempts=0"""
    fs = _fresh_failure_store(tmp_path)
    fs.record_failure("u1", "nga", "err")
    rec = fs.get_failures()[0]
    assert rec["retries"] == 0
    assert rec["reported"] is False
    assert rec["report_attempts"] == 0


def test_record_failure_resets_retries_on_user_retry(tmp_path):
    """同 URL 再次失败（用户重新触发）→ 重置 retries/reported"""
    fs = _fresh_failure_store(tmp_path)
    fs.record_failure("u1", "nga", "e1")
    fs.mark_retried("u1", "e2")
    fs.mark_reported("u1")
    assert fs.get_failures()[0]["retries"] == 1
    assert fs.get_failures()[0]["reported"] is True

    fs.record_failure("u1", "nga", "e3")  # 用户又触发了一次
    rec = fs.get_failures()[0]
    assert rec["retries"] == 0
    assert rec["reported"] is False
    assert rec["count"] == 2


def test_get_retryable_failures_filters(tmp_path):
    """只返回 retries<max 且 reported=False"""
    fs = _fresh_failure_store(tmp_path)
    fs.record_failure("ok", "p1", "e")  # retries=0 reported=False
    fs.record_failure("done", "p2", "e")
    fs.mark_retried("done", "e")
    fs.mark_retried("done", "e")
    fs.mark_retried("done", "e")  # retries=3
    fs.record_failure("reported", "p3", "e")
    fs.mark_reported("reported")

    pending = fs.get_retryable_failures(max_retries=3)
    urls = {r["url"] for r in pending}
    assert urls == {"ok"}
    assert "done" not in urls  # retries=3 已达上限
    assert "reported" not in urls  # 已上报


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


def test_mark_reported_persists(tmp_path):
    fs = _fresh_failure_store(tmp_path)
    fs.record_failure("u1", "p1", "e1")
    fs.mark_reported("u1")
    # reload 验证持久化
    fs2 = _fresh_failure_store(tmp_path)
    assert fs2.get_failures()[0]["reported"] is True


def test_record_failure_stores_report_url(tmp_path):
    """report_url 未传时上报就用 url 本身；传了则覆盖；重新触发时保留最新值并清零尝试次数。"""
    fs = _fresh_failure_store(tmp_path)
    fs.record_failure("BV1xx411c7mD", "bilibili", "e1")
    assert fs.get_failures()[0]["report_url"] == "BV1xx411c7mD"

    fs.mark_report_failed("BV1xx411c7mD")
    fs.record_failure("BV1xx411c7mD", "bilibili", "e2", report_url="https://www.bilibili.com/video/BV1xx411c7mD")
    rec = fs.get_failures()[0]
    assert rec["report_url"] == "https://www.bilibili.com/video/BV1xx411c7mD"
    assert rec["report_attempts"] == 0, "用户重新触发 = 新一轮重试/上报周期，尝试次数应清零"


def test_legacy_record_without_report_fields(tmp_path):
    """上报改造前落盘的记录缺 report_url / report_attempts：按默认值处理，不炸。"""
    import importlib

    import nonebot_plugin_parser.failure_store as fs

    importlib.reload(fs)
    fs._FAILURES_PATH = tmp_path / "parse_failures.json"
    fs._failures = {
        "old": {"url": "old", "platform": "nga", "error": "e", "count": 1, "retries": 3, "reported": False},
    }

    assert fs.mark_report_failed("old") == 1  # 缺字段按 0 起算
    assert [r["url"] for r in fs.get_unreported_failures(3)] == ["old"]

    fs.record_failure("old", "nga", "e2")  # 再次触发：补齐字段
    rec = fs.get_failures()[0]
    assert rec["report_url"] == "old"
    assert rec["report_attempts"] == 0


def test_get_unreported_failures_only_exhausted(tmp_path):
    """只返回 retries>=max 且 reported=False 的记录，按 first_seen 从旧到新，且是拷贝。"""
    fs = _fresh_failure_store(tmp_path)
    fs.record_failure("fresh", "nga", "e")  # 未耗尽：不该上报
    for url in ("old-one", "new-one"):  # 耗尽且未上报
        _exhaust(fs, url)
    _exhaust(fs, "closed")
    fs.mark_reported("closed")  # 耗尽但已终结（被拒收 / 语义异常）

    pending = fs.get_unreported_failures(max_retries=3)
    assert [r["url"] for r in pending] == ["old-one", "new-one"]
    pending[0]["retries"] = 999
    assert fs._failures["old-one"]["retries"] == 3, "返回值应是拷贝，改它不能影响内部状态"


def test_mark_report_failed_counts_and_returns(tmp_path):
    fs = _fresh_failure_store(tmp_path)
    fs.record_failure("u1", "p1", "e1")
    assert fs.mark_report_failed("u1") == 1
    assert fs.mark_report_failed("u1") == 2
    assert fs.get_failures()[0]["report_attempts"] == 2
    assert fs.mark_report_failed("missing") == 0


# ── L3: failure_reporter ──────────────────────────────────────────
# pconfig 的 failure_* 是只读 property，测试里 monkeypatch Config 类的底层字段


@pytest.fixture
def _report_enabled(monkeypatch):
    """开启上报并配置 url（上报公开无需 key）。

    pconfig 的 failure_* 是 @property 返回 self.parser_*（pydantic 字段）。
    monkeypatch 实例的 __dict__ 无效（property 优先）；改 monkeypatch property 本身。
    """
    from nonebot_plugin_parser.config import Config

    monkeypatch.setattr(Config, "failure_report_enabled", property(lambda self: True))
    monkeypatch.setattr(Config, "failure_report_url", property(lambda self: "http://localhost:9999"))


def _use_fake_http(monkeypatch, status_code=200, exc=None):
    """把 httpx.AsyncClient 换成桩，返回记录了请求载荷的类。"""
    from nonebot_plugin_parser import failure_reporter as fr

    code = status_code
    failure = exc

    class _Resp:
        text = "stub"

        def __init__(self, code):
            self.status_code = code

    class _Client:
        status_code = code
        raise_exc = failure
        payloads: ClassVar[list[dict]] = []

        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, *a, **kw):
            _Client.payloads.append(kw["json"])
            if _Client.raise_exc is not None:
                raise _Client.raise_exc
            return _Resp(_Client.status_code)

    monkeypatch.setattr(fr.httpx, "AsyncClient", _Client)
    return _Client


@pytest.mark.asyncio
async def test_report_disabled_returns_skipped(monkeypatch):
    """未启用上报 → SKIPPED，不发请求"""
    from nonebot_plugin_parser import failure_reporter as fr
    from nonebot_plugin_parser.config import Config

    monkeypatch.setattr(Config, "failure_report_enabled", property(lambda self: False))
    client = _use_fake_http(monkeypatch)
    assert await fr.report_failure_record({"url": "u1"}) is fr.ReportOutcome.SKIPPED
    assert client.payloads == []


@pytest.mark.asyncio
@pytest.mark.usefixtures("_report_enabled")
async def test_report_missing_url_returns_skipped(monkeypatch):
    """启用但 url 缺失 → SKIPPED"""
    from nonebot_plugin_parser import failure_reporter as fr
    from nonebot_plugin_parser.config import Config

    monkeypatch.setattr(Config, "failure_report_url", property(lambda self: None))
    assert await fr.report_failure_record({"url": "u1"}) is fr.ReportOutcome.SKIPPED


@pytest.mark.asyncio
@pytest.mark.usefixtures("_report_enabled")
async def test_report_success_marks_reported(monkeypatch, tmp_path):
    """上报成功 → ACCEPTED，记录置 reported；载荷 url 取 report_url"""
    fs = _fresh_failure_store(tmp_path)
    from nonebot_plugin_parser import failure_reporter as fr

    fr.mark_reported = fs.mark_reported  # 指向同一实例
    fs.record_failure("BV1xx411c7mD", "nga", "err", report_url="https://www.bilibili.com/video/BV1xx411c7mD")
    client = _use_fake_http(monkeypatch)

    outcome = await fr.report_failure_record(fs.get_failures()[0])

    assert outcome is fr.ReportOutcome.ACCEPTED
    assert fs.get_failures()[0]["reported"] is True
    assert client.payloads[0]["url"] == "https://www.bilibili.com/video/BV1xx411c7mD"
    assert client.payloads[0]["platform"] == "nga"


@pytest.mark.asyncio
@pytest.mark.usefixtures("_report_enabled")
async def test_report_falls_back_to_record_url(monkeypatch):
    """旧记录没有 report_url 字段 → 上报 url 本身"""
    from nonebot_plugin_parser import failure_reporter as fr

    client = _use_fake_http(monkeypatch)
    await fr.report_failure_record({"url": "u1", "platform": "nga", "error": "e"})
    assert client.payloads[0]["url"] == "u1"


@pytest.mark.asyncio
@pytest.mark.usefixtures("_report_enabled")
async def test_report_truncates_long_fields(monkeypatch):
    """url/error 超过服务端字段上限时截断，而不是整条被 422 拒收"""
    from nonebot_plugin_parser import failure_reporter as fr

    client = _use_fake_http(monkeypatch)
    record = {"url": "u1", "platform": "nga", "error": "x" * 9000, "report_url": "https://a.b/" + "p" * 4000}
    await fr.report_failure_record(record)
    assert len(client.payloads[0]["url"]) == 2048
    assert len(client.payloads[0]["error"]) == 4096


@pytest.mark.asyncio
@pytest.mark.usefixtures("_report_enabled")
@pytest.mark.parametrize("status", [429, 408, 500, 502, 503])
async def test_report_transient_http_status(monkeypatch, status):
    """限流 / 请求超时 / 服务端故障 → TRANSIENT"""
    from nonebot_plugin_parser import failure_reporter as fr

    _use_fake_http(monkeypatch, status_code=status)
    record = {"url": "u1", "platform": "nga", "error": "e"}
    assert await fr.report_failure_record(record) is fr.ReportOutcome.TRANSIENT


@pytest.mark.asyncio
@pytest.mark.usefixtures("_report_enabled")
async def test_report_network_error_is_transient(monkeypatch):
    """连接被拒 / DNS 失败 / 超时 → TRANSIENT（旧实现一律 False 后被标成已上报）"""
    from nonebot_plugin_parser import failure_reporter as fr

    _use_fake_http(monkeypatch, exc=ConnectionError("refused"))
    record = {"url": "u1", "platform": "nga", "error": "e"}
    assert await fr.report_failure_record(record) is fr.ReportOutcome.TRANSIENT


@pytest.mark.asyncio
@pytest.mark.usefixtures("_report_enabled")
@pytest.mark.parametrize("status", [400, 403, 404, 413, 422, 301])
async def test_report_rejected_http_status(monkeypatch, status):
    """确定性拒收 → REJECTED，不标记 reported（由调用方终结并记 ERROR）"""
    from nonebot_plugin_parser import failure_reporter as fr

    _use_fake_http(monkeypatch, status_code=status)
    record = {"url": "u1", "platform": "nga", "error": "e"}
    assert await fr.report_failure_record(record) is fr.ReportOutcome.REJECTED


@pytest.mark.asyncio
@pytest.mark.usefixtures("_report_enabled")
async def test_report_non_success_never_marks_reported(monkeypatch, tmp_path):
    """只有 2xx 才置 reported：429/500/403 之后记录必须保持未上报。"""
    from nonebot_plugin_parser import failure_reporter as fr

    for status in (429, 500, 403):
        per_status_dir = tmp_path / str(status)
        per_status_dir.mkdir()
        fs = _fresh_failure_store(per_status_dir)
        fr.mark_reported = fs.mark_reported
        fs.record_failure("u1", "nga", "err")
        _use_fake_http(monkeypatch, status_code=status)
        await fr.report_failure_record(fs.get_failures()[0])
        assert fs.get_failures()[0]["reported"] is False, f"HTTP {status} 不应把记录标成已上报"


def test_extract_report_url():
    """上报链接取消息原文里覆盖命中片段的绝对 URL；取不到回退命中片段。"""
    import re

    from nonebot_plugin_parser.failure_reporter import extract_report_url

    # 命中片段不带 scheme，但被原文里的绝对 URL 覆盖
    text = "看看这个 https://www.bilibili.com/video/BV1xx411c7mD?p=1 很好看"
    searched = re.search(r"bilibili\.com/video/(BV[0-9A-Za-z]{10})", text)
    assert extract_report_url(searched) == "https://www.bilibili.com/video/BV1xx411c7mD?p=1"

    # 消息含两个 URL、命中在第二个：取第二个
    text = "https://b23.tv/abc123 对比 https://v.douyin.com/AbC_12x/ 这个"
    searched = re.search(r"v\.douyin\.com/[A-Za-z0-9_\-]+", text)
    assert extract_report_url(searched) == "https://v.douyin.com/AbC_12x/"

    # 中文标点截断：URL 末尾的，。不带上
    text = "https://b23.tv/abc123，快看"
    searched = re.search(r"b23\.tv/[A-Za-z\d]+", text)
    assert extract_report_url(searched) == "https://b23.tv/abc123"

    # 裸 ID / 分享文案：没有绝对 URL，回退命中片段
    for text, pattern in [
        ("BV1xx411c7mD", r"BV[0-9A-Za-z]{10}"),
        ("favlist?fid=1", r"favlist\?fid=\d+"),
        ("《长夜余火》精彩片段免费好剧，尽在红果", r"《[^》]+》[^\n]*?免费好剧，尽在红果"),
    ]:
        searched = re.search(pattern, text)
        assert extract_report_url(searched) == searched.group(0)


# ── L3: failure_retry._report_pass 状态机 ────────────────────────


@pytest.fixture
def retry_env(monkeypatch, tmp_path):
    """上报已启用 + 全新 store；返回 (failure_retry 模块, failure_store 模块)。"""
    from nonebot_plugin_parser import failure_retry as fr
    from nonebot_plugin_parser.config import Config

    monkeypatch.setattr(Config, "failure_report_enabled", property(lambda self: True))
    monkeypatch.setattr(Config, "failure_report_url", property(lambda self: "http://localhost:9999"))
    monkeypatch.setattr(Config, "failure_retry_max", property(lambda self: 3))
    monkeypatch.setattr(fr, "_REPORT_SPACING", 0)
    return fr, _fresh_failure_store(tmp_path)


@pytest.mark.asyncio
async def test_report_pass_transient_keeps_record_for_next_round(monkeypatch, retry_env):
    """暂时性失败：记录保持未上报、尝试次数 +1，下一轮继续。"""
    fr, fs = retry_env
    _exhaust(fs, "u1")
    reported: list[str] = []

    async def _transient(record):
        reported.append(record["url"])
        return fr.ReportOutcome.TRANSIENT

    monkeypatch.setattr(fr, "report_failure_record", _transient)

    await fr._report_pass()
    await fr._report_pass()

    rec = fs.get_failures()[0]
    assert rec["reported"] is False
    assert rec["report_attempts"] == 2, "两轮都未成功，应累计两次"
    assert reported == ["u1", "u1"], "下一轮必须再次尝试上报"


@pytest.mark.asyncio
async def test_report_pass_accepted_closes_record(monkeypatch, retry_env):
    fr, fs = retry_env
    _exhaust(fs, "u1")

    async def _accepted(record):
        fr.mark_reported(record["url"])  # 真实实现在 reporter 内标记，这里模拟同一效果
        return fr.ReportOutcome.ACCEPTED

    monkeypatch.setattr(fr, "report_failure_record", _accepted)
    await fr._report_pass()
    assert fs.get_failures()[0]["reported"] is True
    assert fs.get_unreported_failures(3) == []


@pytest.mark.asyncio
async def test_report_pass_rejected_gives_up_immediately(monkeypatch, retry_env):
    """确定性拒收（403/422）：立即终结，不再占后续轮次。"""
    fr, fs = retry_env
    _exhaust(fs, "u1")
    reported: list[str] = []

    async def _rejected(record):
        reported.append(record["url"])
        return fr.ReportOutcome.REJECTED

    monkeypatch.setattr(fr, "report_failure_record", _rejected)

    await fr._report_pass()
    await fr._report_pass()

    assert fs.get_failures()[0]["reported"] is True
    assert reported == ["u1"], "被拒收的记录不应再次上报"


@pytest.mark.asyncio
async def test_report_pass_gives_up_after_max_attempts(monkeypatch, retry_env):
    """连续暂时性失败达到上限后放弃，避免一条坏记录永远占着上报额度。"""
    fr, fs = retry_env
    monkeypatch.setattr(fr, "_MAX_REPORT_ATTEMPTS", 3)
    _exhaust(fs, "u1")
    reported: list[str] = []

    async def _transient(record):
        reported.append(record["url"])
        return fr.ReportOutcome.TRANSIENT

    monkeypatch.setattr(fr, "report_failure_record", _transient)

    for _ in range(5):
        await fr._report_pass()

    assert reported == ["u1"] * 3
    assert fs.get_failures()[0]["report_attempts"] == 3
    assert fs.get_failures()[0]["reported"] is True


@pytest.mark.asyncio
async def test_report_pass_caps_reports_per_run(monkeypatch, retry_env):
    """每轮最多上报 2 条：低于服务端 5 条/分钟/IP 的限流，双实例同出口 IP 仍留余量。"""
    fr, fs = retry_env
    for i in range(5):
        _exhaust(fs, f"u{i}")
    reported: list[str] = []

    async def _accepted(record):
        reported.append(record["url"])
        fr.mark_reported(record["url"])
        return fr.ReportOutcome.ACCEPTED

    monkeypatch.setattr(fr, "report_failure_record", _accepted)

    await fr._report_pass()
    assert len(reported) == 2
    assert fr._MAX_REPORTS_PER_RUN * 2 < 5

    await fr._report_pass()
    assert len(reported) == 4
    await fr._report_pass()
    assert len(reported) == 5, "5 条分三轮报完，不丢也不超限"


@pytest.mark.asyncio
async def test_report_pass_skipped_when_not_configured(monkeypatch, retry_env):
    """未启用 / 未配置 url：不上报，记录原样保留。"""
    fr, fs = retry_env
    from nonebot_plugin_parser.config import Config

    _exhaust(fs, "u1")
    calls: list[str] = []

    async def _must_not_run(record):
        calls.append(record["url"])
        return fr.ReportOutcome.ACCEPTED

    monkeypatch.setattr(fr, "report_failure_record", _must_not_run)
    monkeypatch.setattr(Config, "failure_report_url", property(lambda self: ""))
    await fr._report_pass()
    assert calls == []
    assert fs.get_failures()[0]["reported"] is False


@pytest.mark.asyncio
async def test_report_pass_skipped_when_retry_disabled(monkeypatch, retry_env):
    """max=0（关闭重试）时上报也不参与：与改造前一致，不让每条新失败跳过重试直接上报。"""
    fr, fs = retry_env
    from nonebot_plugin_parser.config import Config

    monkeypatch.setattr(Config, "failure_retry_max", property(lambda self: 0))
    fs.record_failure("u1", "nga", "e")
    calls: list[str] = []

    async def _must_not_run(record):
        calls.append(record["url"])
        return fr.ReportOutcome.ACCEPTED

    monkeypatch.setattr(fr, "report_failure_record", _must_not_run)
    await fr._report_pass()
    assert calls == []
    assert fs.get_failures()[0]["reported"] is False


# ── L2 → L3 衔接：重试耗尽后谁来上报 ──────────────────────────────


class _StubFailingParser:
    def search_url(self, url):
        import re

        return "test", re.search(r"example|BV[0-9A-Za-z]{10}", url)

    async def parse(self, keyword, searched):
        raise RuntimeError("still broken")


@pytest.mark.asyncio
async def test_retry_exhausted_leaves_record_for_report_pass(monkeypatch, retry_env):
    """上报已启用：重试耗尽后保持 reported=False，交给 _report_pass；不再内联上报。"""
    fr, fs = retry_env
    fs.record_failure("https://example.com/x", "test", "initial err")
    monkeypatch.setattr(fr, "_find_parser_for_url", lambda url: _StubFailingParser())

    for _ in range(3):
        for record in fs.get_retryable_failures(3):
            await fr._retry_one(record)

    rec = fs.get_failures()[0]
    assert rec["retries"] == 3
    assert rec["reported"] is False, "上报已启用时不应在这里终结记录"
    assert [r["url"] for r in fs.get_unreported_failures(3)] == ["https://example.com/x"]


@pytest.mark.asyncio
async def test_retry_exhausted_closes_record_when_reporting_off(monkeypatch, retry_env):
    """上报未启用：重试耗尽即标记 reported 终止，否则每轮扫描都白跑。"""
    fr, fs = retry_env
    from nonebot_plugin_parser.config import Config

    monkeypatch.setattr(Config, "failure_report_enabled", property(lambda self: False))
    fs.record_failure("https://example.com/x", "test", "initial err")
    monkeypatch.setattr(fr, "_find_parser_for_url", lambda url: _StubFailingParser())

    for _ in range(3):
        for record in fs.get_retryable_failures(3):
            await fr._retry_one(record)

    assert fs.get_failures()[0]["reported"] is True


@pytest.mark.asyncio
async def test_retry_one_uses_report_url_to_locate_parser(monkeypatch, retry_env):
    """url 是不含域名的匹配片段时，用 report_url（消息原文里的绝对 URL）定位 parser。"""
    fr, fs = retry_env
    fs.record_failure("favlist?fid=1", "bilibili", "err", report_url="https://www.bilibili.com/video/BV1xx411c7mD")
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
    assert looked == ["https://www.bilibili.com/video/BV1xx411c7mD"], "应先试上报链接"
    assert located == ["https://www.bilibili.com/video/BV1xx411c7mD"]


@pytest.mark.asyncio
async def test_retry_one_falls_back_to_record_url(monkeypatch, retry_env):
    """report_url 定位不到时回退原 url（裸 BV 号等两者相同的场景）。"""
    fr, fs = retry_env
    fs.record_failure("BV1xx411c7mD", "bilibili", "err")

    def _find(url):
        return _StubFailingParser() if url == "BV1xx411c7mD" else None

    monkeypatch.setattr(fr, "_find_parser_for_url", _find)
    assert fr._locate({"url": "BV1xx411c7mD", "report_url": "https://example.com/nope"}) is not None
    # 两者相同只查一次
    assert fr._lookup_urls({"url": "a", "report_url": "a"}) == ["a"]


@pytest.mark.asyncio
async def test_run_failure_retry_always_runs_report_pass(monkeypatch, retry_env):
    """没有可重试项时也要走上报轮次：上一轮被限流的记录正等着这一轮。"""
    fr, fs = retry_env
    from nonebot_plugin_parser.config import Config

    monkeypatch.setattr(Config, "failure_retry_enabled", property(lambda self: True))
    calls: list[str] = []

    async def _report_pass():
        calls.append("report")

    monkeypatch.setattr(fr, "_report_pass", _report_pass)
    assert fs.get_retryable_failures(3) == []

    await fr.run_failure_retry()

    assert calls == ["report"]


# ── 回归：失败重试计数不应双倍递增（修复 #1.1）──────────────────────


@pytest.mark.asyncio
async def test_retry_one_failure_increments_retries_by_one(monkeypatch, tmp_path):
    """单次重试失败后 retries 应 +1，而非 +2（历史 bug：mark_retried 与 _retry_one
    对同一 dict 引用各 +1，导致重试预算被腰斩）。

    修复后 get_retryable_failures 返回浅拷贝，_retry_one 不再手动递增。
    """
    import asyncio
    import importlib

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
    # 关闭上报避免网络
    from nonebot_plugin_parser.config import Config

    monkeypatch.setattr(Config, "failure_report_enabled", property(lambda self: False))

    from nonebot_plugin_parser import failure_retry

    pending = fs.get_retryable_failures(max_retries=3)
    assert len(pending) == 1
    await failure_retry._retry_one(pending[0])

    # 关键断言：一次失败 retries 应为 1（而非历史的 2）
    rec = fs.get_failures()[0]
    assert rec["retries"] == 1, f"单次失败 retries 应 +1, 实际 {rec['retries']}(历史双倍计数 bug 重现)"


def test_get_retryable_failures_returns_copy(tmp_path):
    """get_retryable_failures 返回浅拷贝，与 _failures 内部对象解耦。"""
    import importlib

    import nonebot_plugin_parser.failure_store as fs

    importlib.reload(fs)
    fs._FAILURES_PATH = tmp_path / "parse_failures.json"
    fs._failures = fs._load_or_initialize()
    fs.record_failure("u1", "p1", "e1")

    pending = fs.get_retryable_failures(max_retries=3)
    assert pending[0]["url"] == "u1"
    # 修改拷贝不应影响内部 _failures
    pending[0]["retries"] = 999
    assert fs.get_failures()[0]["retries"] == 0
