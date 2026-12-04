"""httpx 客户端统一出口 ``utils.http.new_client``（F16）。

项目约定两项：默认不读环境代理（``trust_env=False``，国内平台直连）、证书校验跟随
``parser_verify_ssl``。此前失败上报与 QQ 音乐增强引擎客户端裸调 ``httpx.AsyncClient``，
两项都是 httpx 默认值（读环境代理、强制校验）；下载层的 rich 进度条在无终端的服务
进程里也照常为每个下载起刷新任务。

捕获 ``httpx.AsyncClient`` 的构造参数做契约验证（与 test_proxy_trust_env 同一思路）。
nonebot_plugin_parser.* 的 import 放测试函数内部。
"""

import inspect
from typing import ClassVar
from pathlib import Path

import pytest

_PROXY = "http://my-proxy:8080"


def _fake_client(monkeypatch, *, post_status: int | None = None) -> dict:
    """替换 httpx 模块上的 AsyncClient（new_client 经模块属性取它），捕获构造参数。"""
    import httpx

    seen: dict = {}

    class _Resp:
        status_code = post_status

    class _FakeClient:
        def __init__(self, **kwargs):
            seen["kwargs"] = kwargs

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def get(self, url, **kwargs):
            return _FakeResponse()

        async def request(self, method, url, **kwargs):
            return _FakeResponse()

        async def post(self, url, **kwargs):
            seen["post"] = (url, kwargs)
            return _Resp()

    class _FakeResponse:
        status_code = 200
        headers = httpx.Headers({"Location": "https://www.example.com/final"})

        def raise_for_status(self):
            pass

        @property
        def url(self):
            return "https://www.example.com/final"

    monkeypatch.setattr(httpx, "AsyncClient", _FakeClient)
    return seen


def _spy_factory(monkeypatch) -> list:
    """记录每次 new_client 的调用参数（仍走真实实现）。"""
    from nonebot_plugin_parser.utils import http as http_mod

    calls: list = []
    real = http_mod.new_client

    def spy(**kwargs):
        calls.append(kwargs)
        return real(**kwargs)

    monkeypatch.setattr(http_mod, "new_client", spy)
    return calls


# ── new_client 自身 ──────────────────────────────────────────────────


def test_new_client_defaults(monkeypatch):
    """默认：不读环境代理、证书校验跟随 parser_verify_ssl、不带 proxy / headers / timeout。"""
    from nonebot_plugin_parser.config import pconfig
    from nonebot_plugin_parser.utils.http import new_client

    seen = _fake_client(monkeypatch)
    monkeypatch.setattr(pconfig, "parser_verify_ssl", True)
    new_client()
    assert seen["kwargs"] == {"trust_env": False, "verify": True}

    monkeypatch.setattr(pconfig, "parser_verify_ssl", False)
    new_client()
    assert seen["kwargs"] == {"trust_env": False, "verify": False}


def test_new_client_explicit_passthrough(monkeypatch):
    from nonebot_plugin_parser.utils.http import new_client

    seen = _fake_client(monkeypatch)
    new_client(
        headers={"a": "b"},
        timeout=5,
        proxy=_PROXY,
        verify=True,
        trust_env=True,
        cookies=None,
        follow_redirects=True,
    )
    assert seen["kwargs"] == {
        "trust_env": True,
        "verify": True,
        "headers": {"a": "b"},
        "timeout": 5,
        "proxy": _PROXY,
        "cookies": None,
        "follow_redirects": True,
    }


def test_new_client_drops_none_fields(monkeypatch):
    from nonebot_plugin_parser.utils.http import new_client

    seen = _fake_client(monkeypatch)
    new_client(headers=None, timeout=None, proxy=None)
    assert set(seen["kwargs"]) == {"trust_env", "verify"}


# ── 调用点都经统一出口 ──────────────────────────────────────────────


async def test_parser_request_goes_through_factory(monkeypatch):
    """BaseParser.request：headers / cookies / follow_redirects / timeout 原样，proxy 为 None 时不传。"""
    from nonebot_plugin_parser.parsers.base import BaseParser

    seen = _fake_client(monkeypatch)
    calls = _spy_factory(monkeypatch)
    parser = BaseParser()

    await parser.request("https://www.example.com/api", cookies={"c": "1"}, timeout=7)

    assert len(calls) == 1
    assert calls[0]["headers"] is parser.headers
    assert calls[0]["cookies"] == {"c": "1"}
    assert calls[0]["timeout"] == 7
    assert calls[0]["follow_redirects"] is False
    assert calls[0]["trust_env"] is False
    assert "proxy" not in seen["kwargs"], "proxy=None 不传给 httpx（直连）"

    await parser.request("https://www.example.com/api", proxy=_PROXY)
    assert seen["kwargs"]["proxy"] == _PROXY
    assert seen["kwargs"]["trust_env"] is False


@pytest.mark.parametrize("func", ["get_redirect_url", "get_final_url"])
async def test_redirect_helpers_go_through_factory(monkeypatch, func):
    from nonebot_plugin_parser.constants import COMMON_TIMEOUT
    from nonebot_plugin_parser.parsers.base import BaseParser

    seen = _fake_client(monkeypatch)
    calls = _spy_factory(monkeypatch)

    await getattr(BaseParser, func)("https://b23.tv/AbCd12", proxy=_PROXY)

    assert len(calls) == 1
    assert calls[0]["follow_redirects"] is (func == "get_final_url")
    assert calls[0]["timeout"] == COMMON_TIMEOUT
    assert seen["kwargs"]["trust_env"] is False, "短链重定向不读环境代理"
    assert seen["kwargs"]["proxy"] == _PROXY


async def test_failure_reporter_goes_through_factory(monkeypatch):
    """失败上报此前裸调 httpx：读环境代理且强制校验证书；现在与项目约定一致。"""
    from nonebot_plugin_parser import failure_reporter as fr
    from nonebot_plugin_parser.config import Config, pconfig

    monkeypatch.setattr(Config, "failure_report_enabled", property(lambda self: True))
    monkeypatch.setattr(Config, "failure_report_url", property(lambda self: "http://localhost:9999"))
    seen = _fake_client(monkeypatch, post_status=200)
    calls = _spy_factory(monkeypatch)

    outcome = await fr.report_failure_record({"url": "https://example.com/x", "platform": "bilibili"})

    assert outcome is fr.ReportOutcome.ACCEPTED
    assert calls == [{"timeout": fr._REPORT_TIMEOUT}]
    assert seen["kwargs"]["trust_env"] is False, "上报不读环境代理"
    assert seen["kwargs"]["verify"] == pconfig.verify_ssl


async def test_qqmusic_engine_client_goes_through_factory(monkeypatch):
    """QQ 音乐增强引擎客户端：timeout / follow_redirects 原样；不读环境代理、证书跟随配置。"""
    from nonebot_plugin_parser.config import pconfig
    from nonebot_plugin_parser.parsers.qqmusic import api

    created: list = []

    class _DummyMusicClient:
        def __init__(self, **kwargs):
            created.append(kwargs)

    monkeypatch.setattr(api, "QQMusicClient", _DummyMusicClient)
    monkeypatch.setattr(api, "_CLIENT", None)
    monkeypatch.setattr(api, "_CLIENT_TASK", None)
    monkeypatch.setattr(pconfig, "parser_proxy", None)
    seen = _fake_client(monkeypatch)
    calls = _spy_factory(monkeypatch)
    try:
        client = api._get_client()
        assert isinstance(client, _DummyMusicClient)
        assert calls == [{"timeout": 45.0, "follow_redirects": True, "proxy": None}]
        assert seen["kwargs"]["trust_env"] is False, "增强引擎客户端不读环境代理"
        assert seen["kwargs"]["verify"] == pconfig.verify_ssl
        assert "proxy" not in seen["kwargs"], "未配代理时直连"

        # 配了 parser_proxy 才走代理
        monkeypatch.setattr(pconfig, "parser_proxy", _PROXY)
        monkeypatch.setattr(api, "_CLIENT", None)
        api._get_client()
        assert seen["kwargs"]["proxy"] == _PROXY
    finally:
        api._CLIENT = None
        api._CLIENT_TASK = None


def test_call_sites_no_longer_construct_httpx_directly():
    """防回归：四处调用点不再直接 new httpx.AsyncClient（经 utils.http.new_client）。"""
    from nonebot_plugin_parser import failure_reporter
    from nonebot_plugin_parser.parsers import base
    from nonebot_plugin_parser.parsers.qqmusic import api

    for module in (base, failure_reporter, api):
        source = Path(module.__file__).read_text(encoding="utf-8")
        assert "AsyncClient(" not in source, f"{module.__name__} 仍在直接构造 httpx.AsyncClient"
        assert "new_client" in inspect.getsource(module)


# ── 下载进度条只在终端下启用 ─────────────────────────────────────────


class _FakeProgress:
    instances: ClassVar[list] = []

    def __init__(self, *args, **kwargs):
        self.tasks: list = []
        self.updates: list = []
        _FakeProgress.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def add_task(self, description, total):
        self.tasks.append((description, total))
        return "task-id"

    def update(self, task_id, **kwargs):
        self.updates.append((task_id, kwargs))


class _Stdout:
    def __init__(self, tty: bool):
        self._tty = tty

    def isatty(self):
        return self._tty


@pytest.fixture
async def downloader():
    from nonebot_plugin_parser.download import StreamDownloader

    instance = StreamDownloader()
    yield instance
    await instance.close()


async def test_progress_disabled_without_tty(monkeypatch, downloader):
    """非终端（容器 / systemd）：不起 Progress，update 回调退化为空操作。"""
    import sys

    from nonebot_plugin_parser import download

    _FakeProgress.instances.clear()
    monkeypatch.setattr(download, "Progress", _FakeProgress)
    monkeypatch.setattr(sys, "stdout", _Stdout(tty=False))

    with downloader.rich_progress("video.mp4", 1024) as update:
        update(completed=512)
        update(advance=10)

    assert _FakeProgress.instances == [], "无终端不应创建 Progress"


async def test_progress_enabled_on_tty(monkeypatch, downloader):
    """终端下照常：建任务、update 转发给 progress.update。"""
    import sys

    from nonebot_plugin_parser import download

    _FakeProgress.instances.clear()
    monkeypatch.setattr(download, "Progress", _FakeProgress)
    monkeypatch.setattr(sys, "stdout", _Stdout(tty=True))

    with downloader.rich_progress("video.mp4", 1024) as update:
        update(completed=512)

    progress = _FakeProgress.instances[-1]
    assert progress.tasks == [("video.mp4", 1024)]
    assert progress.updates == [("task-id", {"completed": 512})]


async def test_progress_handles_missing_stdout(monkeypatch, downloader):
    """stdout 为 None（pythonw 等无标准流的嵌入场景）也按非终端处理，不抛。"""
    import sys

    from nonebot_plugin_parser import download

    _FakeProgress.instances.clear()
    monkeypatch.setattr(download, "Progress", _FakeProgress)
    monkeypatch.setattr(sys, "stdout", None)

    with downloader.rich_progress("video.mp4") as update:
        update(completed=1)

    assert _FakeProgress.instances == []
