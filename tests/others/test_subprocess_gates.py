"""子进程并发闸门（F07）与跨机缓存指纹（F08）。

F07：ffmpeg 类子进程与外部下载器（tdl / yt-dlp）此前都没有并发上限，只有 HTTP 下载
有 ``_DOWNLOAD_SEM``。闸门只在最内层每次拉起进程时占用，任何复合操作不得跨调用持有
（嵌套占坑会死锁）。用例全部打桩子进程，不依赖本机有 ffmpeg / tdl / 网络。

nonebot_plugin_parser.* 的 import 放测试函数内部。
"""

import re
import time
import asyncio
import inspect
import threading
from types import SimpleNamespace
from pathlib import Path

_NEW_FINGERPRINT_FIELDS = (
    "parser_render_type",
    "parser_custom_font",
    "parser_emoji_cdn",
    "parser_emoji_style",
    "parser_need_forward_contents",
    "parser_append_url",
    "parser_bili_video_quality",
    "parser_douyin_note_slideshow",
    "parser_douyin_slideshow_per_image",
    "parser_douyin_slideshow_max_duration",
)


class _Peak:
    """记录异步桩的并发峰值。"""

    def __init__(self):
        self.active = 0
        self.peak = 0

    def enter(self):
        self.active += 1
        self.peak = max(self.peak, self.active)

    def exit(self):
        self.active -= 1


class _FakeProc:
    returncode = 0

    async def communicate(self):
        return b"", b""

    def kill(self):
        pass

    async def wait(self):
        return 0


def _fake_exec(peak: _Peak, permits: list | None = None):
    async def _create(*cmd, **kwargs):
        peak.enter()
        if permits is not None:
            permits.append(None)
        try:
            await asyncio.sleep(0.01)
        finally:
            peak.exit()
        return _FakeProc()

    return _create


async def test_ffmpeg_gate_caps_concurrency_at_four(monkeypatch):
    """T-F07-1：20 个并发子进程，观测到的最大并发恰好是闸门上限 4，且许可全部归还。"""
    from nonebot_plugin_parser.utils import media

    peak = _Peak()
    monkeypatch.setattr(media.asyncio, "create_subprocess_exec", _fake_exec(peak))

    results = await asyncio.gather(*(media._run_subprocess(["fake-ffmpeg"]) for _ in range(20)))

    assert len(results) == 20
    assert peak.peak == 4, f"并发峰值应恰为闸门上限 4（既不超也不更紧），实际 {peak.peak}"
    assert media._FFMPEG_SEM._value == 4, "子进程结束后许可必须全部归还"


async def test_composite_operation_does_not_deadlock_under_saturation(monkeypatch):
    """T-F07-2：闸门被占满时，多段依次调用（幻灯片合成形态）排队后照常跑完，不死锁。"""
    from nonebot_plugin_parser.utils import media

    peak = _Peak()
    monkeypatch.setattr(media.asyncio, "create_subprocess_exec", _fake_exec(peak))

    for _ in range(4):  # 人为占满闸门
        await media._FFMPEG_SEM.acquire()
    try:

        async def _composite():
            for _ in range(3):  # 合并 / 转码 / 抽帧依次调用，每段各带超时
                await asyncio.wait_for(media._run_subprocess(["fake-ffmpeg"]), timeout=5)

        task = asyncio.create_task(_composite())
        await asyncio.sleep(0.02)
        assert not task.done(), "闸门占满时复合操作应排队而不是越过闸门"
        for _ in range(4):
            media._FFMPEG_SEM.release()
        await asyncio.wait_for(task, timeout=5)  # 能跑完即未死锁
    finally:
        while media._FFMPEG_SEM._value < 4:  # 断言失败时也把许可还回去，不连累别的用例
            media._FFMPEG_SEM.release()


def test_ffmpeg_gate_has_a_single_acquisition_point():
    """防回归：ffmpeg 闸门只在 _run_subprocess 一处获取，其它模块不得持有（嵌套占坑会死锁）。"""
    from nonebot_plugin_parser.utils import media

    assert inspect.getsource(media).count("async with _FFMPEG_SEM") == 1
    package_root = Path(media.__file__).resolve().parents[1]
    holders = [
        path.relative_to(package_root).as_posix()
        for path in package_root.rglob("*.py")
        if path != Path(media.__file__).resolve() and "_FFMPEG_SEM" in path.read_text(encoding="utf-8")
    ]
    assert holders == [], f"以下模块不该直接持有 ffmpeg 闸门: {holders}"


async def test_external_downloader_gate_caps_tdl_and_spares_ffmpeg_gate(monkeypatch):
    """T-F07-3：tdl 并发 ≤ 2，且不占用 ffmpeg 闸门。"""
    from nonebot_plugin_parser.utils import media
    from nonebot_plugin_parser.download import tdl, gates

    peak = _Peak()
    ffmpeg_permits: list[int] = []

    async def _create(*cmd, **kwargs):
        ffmpeg_permits.append(media._FFMPEG_SEM._value)
        return await _fake_exec(peak)(*cmd, **kwargs)

    monkeypatch.setattr(tdl.asyncio, "create_subprocess_exec", _create)

    results = await asyncio.gather(*(tdl._run(["tdl", "dl", "-f", str(i)]) for i in range(10)))

    assert len(results) == 10
    assert peak.peak == 2, f"tdl 并发峰值应为 2，实际 {peak.peak}"
    assert gates._EXTERNAL_DL_SEM is not media._FFMPEG_SEM, "外部下载器与 ffmpeg 是两把独立的闸门"
    assert set(ffmpeg_permits) == {4}, "外部下载期间 ffmpeg 闸门的 4 个许可应原封不动"
    assert gates._EXTERNAL_DL_SEM._value == 2


async def test_external_downloader_gate_caps_ytdlp(monkeypatch, tmp_path):
    """T-F07-3：yt-dlp 的 download 调用同样受限（与 tdl 共用一把闸门）；秒级的 extract 不占。"""
    from nonebot_plugin_parser.utils import media
    from nonebot_plugin_parser.config import Config
    from nonebot_plugin_parser.download import gates
    from nonebot_plugin_parser.download import ytdlp as ytdlp_mod

    lock = threading.Lock()
    counter = {"active": 0, "peak": 0}

    class _FakeYoutubeDL:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def download(self, urls):
            with lock:
                counter["active"] += 1
                counter["peak"] = max(counter["peak"], counter["active"])
            try:
                time.sleep(0.02)
            finally:
                with lock:
                    counter["active"] -= 1

    async def _fake_extract(self, url, cookiefile=None):
        return SimpleNamespace(duration=10)

    monkeypatch.setattr(ytdlp_mod.yt_dlp, "YoutubeDL", _FakeYoutubeDL)
    monkeypatch.setattr(ytdlp_mod.YtdlpDownloader, "extract_video_info", _fake_extract)
    monkeypatch.setattr(Config, "cache_dir", property(lambda self: tmp_path))

    downloader = ytdlp_mod.YtdlpDownloader()
    # URL 各不相同，避开同 URL 串行锁；download_video 经 auto_task 返回 Task
    await asyncio.gather(*(downloader.download_video(f"https://example.com/{i}") for i in range(6)))

    assert counter["peak"] == 2, f"yt-dlp 并发峰值应为 2，实际 {counter['peak']}"
    assert gates._EXTERNAL_DL_SEM._value == 2
    assert media._FFMPEG_SEM._value == 4


async def test_extract_video_info_does_not_take_external_gate(monkeypatch):
    """T-F07-3：秒级的 extract_video_info 不占外部下载闸门 —— 闸门被占满时它照常返回。"""
    from nonebot_plugin_parser.download import gates
    from nonebot_plugin_parser.download import ytdlp as ytdlp_mod

    class _FakeYoutubeDL:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def extract_info(self, url, download=False):
            return {
                "title": "t",
                "channel": "c",
                "uploader": "u",
                "duration": 10,
                "timestamp": 0,
                "thumbnail": "",
                "description": "",
                "channel_id": "uc-fake-channel",
            }

    monkeypatch.setattr(ytdlp_mod.yt_dlp, "YoutubeDL", _FakeYoutubeDL)
    for _ in range(2):  # 人为占满外部下载闸门
        await gates._EXTERNAL_DL_SEM.acquire()
    try:
        info = await asyncio.wait_for(
            ytdlp_mod.YtdlpDownloader().extract_video_info("https://example.com/info"), timeout=5
        )
        assert info.duration == 10
    finally:
        while gates._EXTERNAL_DL_SEM._value < 2:  # 断言失败时也归还许可
            gates._EXTERNAL_DL_SEM.release()


def test_external_gate_is_held_only_at_download_points():
    """防回归：外部下载闸门的获取点只有 tdl._run 与 yt-dlp 的两处 download 调用。"""
    from nonebot_plugin_parser.download import tdl, gates
    from nonebot_plugin_parser.download import ytdlp as ytdlp_mod

    assert gates._EXTERNAL_DL_SEM._value == 2
    assert inspect.getsource(tdl).count("async with _EXTERNAL_DL_SEM") == 1
    assert inspect.getsource(ytdlp_mod).count("async with _EXTERNAL_DL_SEM") == 2


# ── F08：跨机缓存指纹 ──────────────────────────────────────────────


def test_fingerprint_changes_with_any_listed_field(monkeypatch):
    """T-F08-1：清单内任一配置变化 → 指纹变化；清单里的名字必须是真实的配置字段。"""
    from nonebot_plugin_parser.api import rcache
    from nonebot_plugin_parser.config import Config, pconfig

    names = rcache._FINGERPRINT_FIELDS
    assert all(name in Config.model_fields for name in names), "清单里有不存在的字段名"

    rcache._cfg_fp_cache = None
    try:
        baseline = rcache.cfg_fingerprint()
        for name in names:
            original = getattr(pconfig, name)
            monkeypatch.setattr(pconfig, name, object())
            rcache._cfg_fp_cache = None
            assert rcache.cfg_fingerprint() != baseline, f"改 {name} 没有改变指纹"
            monkeypatch.setattr(pconfig, name, original)
        rcache._cfg_fp_cache = None
        assert rcache.cfg_fingerprint() == baseline, "配置复原后指纹应复原"
    finally:
        rcache._cfg_fp_cache = None


def test_default_key_format_is_unchanged():
    """T-F08-2：键格式不变（pcache:v1:<8 位指纹>:<32 位 url 键>），新增的 10 项确实登记在册。"""
    from nonebot_plugin_parser.api import rcache

    rcache._cfg_fp_cache = None
    try:
        key = rcache.make_key("https://example.com/x")
        assert re.fullmatch(r"pcache:v1:[0-9a-f]{8}:[0-9a-f]{32}", key), key
        assert rcache.cfg_fingerprint() == rcache.cfg_fingerprint(), "同一进程内指纹应稳定"
    finally:
        rcache._cfg_fp_cache = None
    listed = rcache._FINGERPRINT_FIELDS
    for name in _NEW_FINGERPRINT_FIELDS:
        assert name in listed, f"{name} 影响解析产物形态，必须登记到指纹清单"
