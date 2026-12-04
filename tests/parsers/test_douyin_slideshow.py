"""抖音图文（静态图/实况照片 + BGM）合成幻灯片视频发送的测试。

覆盖三层：

- parse_slides 决策：有 BGM + 开关开 + ffmpeg 可用 → 全部媒体（含实况照片）
  合并合成单条视频；开关关 / ffmpeg 缺失 / 无 BGM → 回退逐张发图 + 逐条实况
  （旧行为）
- ``_compose_slideshow`` 降级链：单媒体失败用剩余项继续、BGM 失败降级无声、
  全部媒体失败抛 DownloadException
- ``media_to_slideshow`` 真实 ffmpeg 合成（本机无 ffmpeg 时 skip）
"""

import json
import asyncio
from shutil import which
from typing import ClassVar
from pathlib import Path

import pytest

# nonebot 插件加载依赖 conftest 先初始化, 插件内模块一律在测试函数内导入

# 纯静态图文（旧 slides 格式）: 3 张无 video 的图 + music.play_url。
# 字段名是 open-api 形态实测真实形状 (2026-09-27 slides/7689698548245879931);
# 曾误写成 play_addr (Video 侧字段名), msgspec 静默丢弃导致线上 BGM 恒丢。
_STATIC_NOTE_PAYLOAD = {
    "aweme_detail": {
        "author": {
            "nickname": "测试作者",
            "avatar_thumb": {"url_list": ["https://example.com/avatar.jpg"]},
        },
        "desc": "图文描述 #标签",
        "create_time": 1734761606,
        "images": [{"url_list": [f"https://p3-pc-sign.douyinpic.com/slides{i}.jpg"]} for i in range(3)],
        "music": {
            "play_url": {
                "uri": "https://sf6-cdn-tos.douyinstatic.com/obj/ies-music/bgm_001.mp3",
                "url_list": ["https://www.douyin.com/aweme/v1/play/?music_id=bgm_001"],
            }
        },
    }
}

_STATIC_NOTE_VID = "7450744229229235000"


class _MockResp:
    status_code = 200

    def __init__(self, raw: bytes):
        self.content = raw
        self.text = raw.decode("utf-8")

    headers: ClassVar[dict[str, str]] = {"content-type": "application/json"}

    @property
    def url(self):
        return "https://www.douyin.com/aweme/v1/web/aweme/detail/"


def _make_parser(monkeypatch, *, ffmpeg_ok=True, payload=None):
    """构造 mock 好请求/下载层的 DouyinParser, 返回 (parser, downloads 记录)。"""
    from nonebot_plugin_parser import utils as utils_mod
    from nonebot_plugin_parser.parsers import DouyinParser

    parser = DouyinParser()
    raw = json.dumps(payload or _STATIC_NOTE_PAYLOAD).encode("utf-8")

    async def _fake_request(url, *args, **kwargs):
        if "aweme/v1/web/aweme/detail" in str(url):
            return _MockResp(raw)
        raise RuntimeError(f"unexpected URL: {url}")

    downloads = {"img": [], "audio": [], "video": []}

    async def _img(url, *args, **kwargs):
        downloads["img"].append(url)
        # 路径由 URL 确定, 断言不依赖任务调度顺序
        return Path(f"/fake/{url.rsplit('/', 1)[-1]}")

    video_counter = {"n": 0}

    async def _vid(url, *args, **kwargs):
        downloads["video"].append(url)
        video_counter["n"] += 1
        return Path(f"/fake/live{video_counter['n']}.mp4")

    async def _audio(url, *args, **kwargs):
        downloads["audio"].append(url)
        return Path("/fake/bgm.mp3")

    monkeypatch.setattr(parser, "request", _fake_request)
    monkeypatch.setattr(parser.downloader, "download_img", lambda url, **kw: asyncio.create_task(_img(url, **kw)))
    monkeypatch.setattr(parser.downloader, "download_video", lambda url, **kw: asyncio.create_task(_vid(url, **kw)))
    monkeypatch.setattr(parser.downloader, "download_audio", lambda url, **kw: asyncio.create_task(_audio(url, **kw)))
    monkeypatch.setattr(utils_mod, "ffmpeg_available", lambda: ffmpeg_ok)
    return parser, downloads


async def test_slideshow_replaces_images_when_bgm_present(monkeypatch):
    """有 BGM + 开关开 + ffmpeg 可用 → 单条合成视频替代逐张发图。"""
    from nonebot_plugin_parser import utils as utils_mod
    from nonebot_plugin_parser.config import pconfig

    parser, downloads = _make_parser(monkeypatch, ffmpeg_ok=True)

    composed = {}

    async def _fake_compose(segments, audio_path, output_path, **kwargs):
        composed["segments"] = list(segments)
        composed["audio_path"] = audio_path
        return Path("/fake/slideshow.mp4")

    monkeypatch.setattr(utils_mod, "media_to_slideshow", _fake_compose)
    monkeypatch.setattr(pconfig, "parser_douyin_note_slideshow", True)

    result = await parser.parse_slides(_STATIC_NOTE_VID)

    assert result.img_contents == [], "有 BGM 时静态图应被合成视频替代, 不再逐张发图"
    assert len(result.video_contents) == 1, "应产出 1 条合成视频内容"

    video = result.video_contents[0]
    assert await video.get_path() == Path("/fake/slideshow.mp4")
    assert downloads["audio"], "BGM 应被下载"
    assert "music_id=bgm_001" in downloads["audio"][0]
    # 封面复用首图下载任务, 3 张 slides 图之外没有额外图片下载(头像除外)
    slides_downloads = [u for u in downloads["img"] if "slides" in u]
    assert len(slides_downloads) == 3
    assert await video.get_cover_path() == Path("/fake/slides0.jpg")
    # 合成拿到全部 3 张图(均为 image 段)与 BGM
    assert composed["segments"] == [(Path(f"/fake/slides{i}.jpg"), "image") for i in range(3)]
    assert composed["audio_path"] == Path("/fake/bgm.mp3")

    # 降级出口接线: 合成失败时渲染层可惰性回退逐项直发(旧行为),
    # 静默丢掉 fallback= 会让整个降级机制沦为死代码
    from nonebot_plugin_parser.parsers import ImageContent

    assert video.fallback is not None, "合成视频应携带 fallback 降级工厂"
    fallback_items = video.fallback()
    assert len(fallback_items) == 3, "降级工厂应产出 3 张原始图"
    assert all(isinstance(item, ImageContent) for item in fallback_items)


async def test_mixed_note_merges_into_single_video(monkeypatch):
    """静态图 + 实况照片混排 → 合并为单条视频。

    回归: 旧实现幻灯片 + 每条实况各发一条视频 (2026-09-29 线上 4ueJKZQ0tpI
    实测发了两条); 现实现全部媒体按原帖顺序合入同一条幻灯片。
    """
    from nonebot_plugin_parser import utils as utils_mod
    from nonebot_plugin_parser.config import pconfig

    payload = json.loads(json.dumps(_STATIC_NOTE_PAYLOAD))
    payload["aweme_detail"]["images"] = [
        {"url_list": ["https://p3-pc-sign.douyinpic.com/mix0.jpg"]},
        {
            "url_list": ["https://p3-pc-sign.douyinpic.com/live_pic.jpg"],
            "video": {
                "play_addr": {"url_list": ["https://www.douyin.com/aweme/v1/play/?file_id=live1"]},
                "cover": {"url_list": ["https://p3-pc-sign.douyinpic.com/live1_cover.jpg"]},
                "duration": 3000,
            },
        },
    ]
    parser, downloads = _make_parser(monkeypatch, payload=payload)

    async def _fake_compose(segments, audio_path, output_path, **kwargs):
        return Path("/fake/slideshow.mp4")

    monkeypatch.setattr(utils_mod, "media_to_slideshow", _fake_compose)
    monkeypatch.setattr(pconfig, "parser_douyin_note_slideshow", True)

    result = await parser.parse_slides(_STATIC_NOTE_VID)

    assert len(result.video_contents) == 1, "混排应合并为单条视频, 不再幻灯片+实况各一条"
    assert result.img_contents == []
    video = result.video_contents[0]
    assert await video.get_path() == Path("/fake/slideshow.mp4"), "合成任务应正常完成"
    assert len(downloads["video"]) == 1, "实况视频应作为媒体段下载"
    assert "play" in downloads["video"][0], "实况视频应作为媒体段下载"
    assert len(downloads["audio"]) == 1, "BGM 只下载一次"


async def test_all_live_note_merges_into_single_video(monkeypatch):
    """纯实况照片帖 → 也合成为单条视频 (旧行为: 每条实况单独发)。"""
    from nonebot_plugin_parser import utils as utils_mod
    from nonebot_plugin_parser.config import pconfig

    payload = json.loads(json.dumps(_STATIC_NOTE_PAYLOAD))
    payload["aweme_detail"]["images"] = [
        {
            "url_list": [f"https://p3-pc-sign.douyinpic.com/live_pic{i}.jpg"],
            "video": {
                "play_addr": {"url_list": [f"https://www.douyin.com/aweme/v1/play/?file_id=live{i}"]},
                "cover": {"url_list": [f"https://p3-pc-sign.douyinpic.com/live{i}_cover.jpg"]},
                "duration": 3000,
            },
        }
        for i in range(2)
    ]
    parser, downloads = _make_parser(monkeypatch, payload=payload)

    async def _fake_compose(segments, audio_path, output_path, **kwargs):
        assert [k for _, k in segments] == ["video", "video"], "纯实况帖应全部为 video 段"
        return Path("/fake/slideshow.mp4")

    monkeypatch.setattr(utils_mod, "media_to_slideshow", _fake_compose)
    monkeypatch.setattr(pconfig, "parser_douyin_note_slideshow", True)

    result = await parser.parse_slides(_STATIC_NOTE_VID)

    assert len(result.video_contents) == 1
    assert result.img_contents == []
    video = result.video_contents[0]
    assert await video.get_path() == Path("/fake/slideshow.mp4")
    assert len(downloads["video"]) == 2
    # 无静态图项 → 封面走第一条实况封面直链
    assert await video.get_cover_path() == Path("/fake/live0_cover.jpg")


async def test_slideshow_disabled_falls_back_to_images(monkeypatch):
    """开关关闭 → 回退逐张发图（旧行为）。"""
    from nonebot_plugin_parser.config import pconfig

    parser, downloads = _make_parser(monkeypatch, ffmpeg_ok=True)
    monkeypatch.setattr(pconfig, "parser_douyin_note_slideshow", False)

    result = await parser.parse_slides(_STATIC_NOTE_VID)

    assert len(result.img_contents) == 3
    assert result.video_contents == []
    assert downloads["audio"] == [], "逐张发图路径不应下载 BGM"


async def test_slideshow_ffmpeg_missing_falls_back_to_images(monkeypatch):
    """ffmpeg 不可用 → 回退逐张发图, 避免合成失败连图都丢。"""
    from nonebot_plugin_parser.config import pconfig

    parser, _ = _make_parser(monkeypatch, ffmpeg_ok=False)
    monkeypatch.setattr(pconfig, "parser_douyin_note_slideshow", True)

    result = await parser.parse_slides(_STATIC_NOTE_VID)

    assert len(result.img_contents) == 3
    assert result.video_contents == []


async def test_slideshow_no_bgm_falls_back_to_images(monkeypatch):
    """图文无 music.play_addr → 没有可合成的音频, 逐张发图。"""
    from nonebot_plugin_parser.config import pconfig

    payload = json.loads(json.dumps(_STATIC_NOTE_PAYLOAD))
    del payload["aweme_detail"]["music"]
    parser, _ = _make_parser(monkeypatch, ffmpeg_ok=True, payload=payload)
    monkeypatch.setattr(pconfig, "parser_douyin_note_slideshow", True)

    result = await parser.parse_slides(_STATIC_NOTE_VID)

    assert len(result.img_contents) == 3
    assert result.video_contents == []


async def test_legacy_mode_sends_itemized_images_with_bgm_audio(monkeypatch):
    """群级「逐项发送」开关开启 → 不合成, 图片逐项 + 纯静态图文补发一条 BGM 音频。

    与全局配置关闭(``test_slideshow_disabled_falls_back_to_images``)不同:
    逐项模式是管理员主动选择的形态, 纯静态图文的 BGM 否则无处安放, 要补发
    音频让「图片和音频」完整。
    """
    from nonebot_plugin_parser import douyin_slides_switch as slides_switch
    from nonebot_plugin_parser.parsers import AudioContent, ImageContent

    parser, downloads = _make_parser(monkeypatch, ffmpeg_ok=True)

    async def _legacy_on():
        return True

    # _build_slides_result 函数体内 `from ...douyin_slides_switch import` 为调用
    # 时导入, patch 模块属性即可生效
    monkeypatch.setattr(slides_switch, "current_slides_legacy_mode", _legacy_on)

    result = await parser.parse_slides(_STATIC_NOTE_VID)

    assert len(result.img_contents) == 3
    assert all(isinstance(cont, ImageContent) for cont in result.img_contents)
    assert result.video_contents == [], "逐项发送模式不应合成幻灯片视频"
    assert len(result.audio_contents) == 1, "纯静态图文应补发一条 BGM 音频"
    assert isinstance(result.audio_contents[0], AudioContent)
    assert await result.audio_contents[0].get_path() == Path("/fake/bgm.mp3")
    assert len(downloads["audio"]) == 1
    assert "music_id=bgm_001" in downloads["audio"][0]


async def test_legacy_mode_mixed_note_no_standalone_audio(monkeypatch):
    """逐项模式 + 混排帖: 图片逐项 + 实况视频(BGM 已并入), 不再补发独立音频。"""
    from nonebot_plugin_parser import douyin_slides_switch as slides_switch

    payload = json.loads(json.dumps(_STATIC_NOTE_PAYLOAD))
    payload["aweme_detail"]["images"] = [
        {"url_list": ["https://p3-pc-sign.douyinpic.com/mix0.jpg"]},
        {
            "url_list": ["https://p3-pc-sign.douyinpic.com/live_pic.jpg"],
            "video": {
                "play_addr": {"url_list": ["https://www.douyin.com/aweme/v1/play/?file_id=live1"]},
                "cover": {"url_list": ["https://p3-pc-sign.douyinpic.com/live1_cover.jpg"]},
                "duration": 3000,
            },
        },
    ]
    parser, _ = _make_parser(monkeypatch, payload=payload)

    async def _legacy_on():
        return True

    monkeypatch.setattr(slides_switch, "current_slides_legacy_mode", _legacy_on)

    result = await parser.parse_slides(_STATIC_NOTE_VID)

    assert len(result.img_contents) == 1
    assert len(result.dynamic_contents) == 1, "实况照片应作为逐条视频内容"
    assert result.audio_contents == [], "BGM 已并入实况视频, 不重复发独立音频"


async def test_compose_slideshow_partial_failures(monkeypatch):
    """降级链: 单媒体失败用剩余项继续, BGM 失败降级无声。"""
    from nonebot_plugin_parser import utils as utils_mod
    from nonebot_plugin_parser.parsers import DouyinParser
    from nonebot_plugin_parser.exception import DownloadException

    async def _ok(name):
        return Path(f"/fake/{name}")

    async def _fail() -> Path:
        raise DownloadException("媒体下载失败")

    tasks = [
        asyncio.create_task(_ok("a.jpg")),
        asyncio.create_task(_fail()),
        asyncio.create_task(_ok("live1.mp4")),
    ]
    kinds = ["image", "image", "video"]
    audio_task = asyncio.create_task(_fail())

    captured = {}

    async def _fake_compose(segments, audio_path, output_path, **kwargs):
        captured["segments"] = list(segments)
        captured["audio_path"] = audio_path
        return Path("/fake/out.mp4")

    monkeypatch.setattr(utils_mod, "media_to_slideshow", _fake_compose)

    parser = DouyinParser()
    out = await parser._compose_slideshow(tasks, kinds, audio_task, Path("/fake/out.mp4"))

    assert out == Path("/fake/out.mp4")
    assert captured["segments"] == [(Path("/fake/a.jpg"), "image"), (Path("/fake/live1.mp4"), "video")]
    assert captured["audio_path"] is None, "BGM 下载失败应降级为 None(无声)"


async def test_compose_slideshow_all_images_failed(monkeypatch):
    """全部媒体下载失败 → DownloadException, 渲染层跳过该内容。"""
    from nonebot_plugin_parser import utils as utils_mod
    from nonebot_plugin_parser.parsers import DouyinParser
    from nonebot_plugin_parser.exception import DownloadException

    async def _fail() -> Path:
        raise DownloadException("媒体下载失败")

    tasks = [asyncio.create_task(_fail()) for _ in range(3)]
    kinds = ["image"] * 3
    audio_task = asyncio.create_task(_fail())

    async def _unexpected(*args, **kwargs):
        raise AssertionError("全媒体失败不应走到合成")

    monkeypatch.setattr(utils_mod, "media_to_slideshow", _unexpected)

    parser = DouyinParser()
    with pytest.raises(DownloadException):
        await parser._compose_slideshow(tasks, kinds, audio_task, Path("/fake/out.mp4"))


async def test_compose_slideshow_conversion_timeout(monkeypatch):
    """转换段(ffmpeg 编码)超合成超时 → DownloadException, 不无限阻塞消息。"""
    from nonebot_plugin_parser import utils as utils_mod
    from nonebot_plugin_parser.config import pconfig
    from nonebot_plugin_parser.parsers import DouyinParser
    from nonebot_plugin_parser.exception import DownloadException

    monkeypatch.setattr(pconfig, "parser_douyin_slideshow_timeout", 1)

    async def _slow(segments, audio_path, output_path, **kwargs):
        await asyncio.sleep(5)
        raise AssertionError("应被 wait_for 超时打断")

    monkeypatch.setattr(utils_mod, "media_to_slideshow", _slow)

    async def _ok() -> Path:
        return Path("/fake/a.jpg")

    parser = DouyinParser()
    with pytest.raises(DownloadException):
        await parser._compose_slideshow(
            [asyncio.create_task(_ok())], ["image"], asyncio.create_task(_ok()), Path("/fake/out.mp4")
        )


async def test_compose_slideshow_timeout_decoupled_from_video_send_timeout(monkeypatch):
    """合成超时独立于 video_send_timeout: 后者再大也不放宽前者(2026-10-11 线上
    合成超时事故回归: 30s 的 video_send_timeout 掐死长合成)。"""
    from nonebot_plugin_parser import utils as utils_mod
    from nonebot_plugin_parser.config import pconfig
    from nonebot_plugin_parser.parsers import DouyinParser
    from nonebot_plugin_parser.exception import DownloadException

    monkeypatch.setattr(pconfig, "parser_video_send_timeout", 600)
    monkeypatch.setattr(pconfig, "parser_douyin_slideshow_timeout", 1)

    async def _slow(segments, audio_path, output_path, **kwargs):
        await asyncio.sleep(5)

    monkeypatch.setattr(utils_mod, "media_to_slideshow", _slow)

    async def _ok() -> Path:
        return Path("/fake/a.jpg")

    parser = DouyinParser()
    with pytest.raises(DownloadException):
        await parser._compose_slideshow(
            [asyncio.create_task(_ok())], ["image"], asyncio.create_task(_ok()), Path("/fake/out.mp4")
        )


async def test_compose_slideshow_wraps_oserror(monkeypatch):
    """OSError(磁盘满/Windows 文件占用)也包成 DownloadException, 不打断整条消息渲染。"""
    from nonebot_plugin_parser import utils as utils_mod
    from nonebot_plugin_parser.parsers import DouyinParser
    from nonebot_plugin_parser.exception import DownloadException

    async def _boom(segments, audio_path, output_path, **kwargs):
        raise PermissionError("file in use")

    monkeypatch.setattr(utils_mod, "media_to_slideshow", _boom)

    async def _ok() -> Path:
        return Path("/fake/a.jpg")

    parser = DouyinParser()
    with pytest.raises(DownloadException):
        await parser._compose_slideshow(
            [asyncio.create_task(_ok())], ["image"], asyncio.create_task(_ok()), Path("/fake/out.mp4")
        )


async def test_slideshow_validates_output_duration(monkeypatch, tmp_path):
    """ffmpeg rc=0 但产物探不出时长(如输入静默失败) → RuntimeError, 半截文件不进缓存。"""
    from nonebot_plugin_parser.utils import media as media_mod
    from nonebot_plugin_parser.utils import media_to_slideshow

    async def _fake_exec(cmd):
        # 模拟 rc=0 且写出了残缺产物
        Path(cmd[-1]).write_bytes(b"")

    async def _fake_probe(path):
        return None

    async def _fake_size(path):
        return (400, 300)

    monkeypatch.setattr(media_mod, "exec_ffmpeg_cmd", _fake_exec)
    monkeypatch.setattr(media_mod, "probe_media_duration", _fake_probe)
    monkeypatch.setattr(media_mod, "_probe_image_size", _fake_size)

    img = tmp_path / "img.jpg"
    img.write_bytes(b"x")
    out = tmp_path / "out.mp4"
    with pytest.raises(RuntimeError, match="时长异常"):
        await media_to_slideshow([(img, "image")], None, out)
    assert not out.exists(), "半截产物不得 replace 进缓存"
    assert not list(tmp_path.glob("*_tmp.mp4")), "临时产物应被清理"


# ---------------------------------------------------------------------------
# 真实 ffmpeg 合成（仓库自带真实 BGM 样本 audio_sources/music_playurl.mp3,
# 时长 16.1175s: 2 图 → 每图 min(5, 8.06)=5s 循环快切, 总长 ≈16.1s=BGM）
# ---------------------------------------------------------------------------

ffmpeg_missing = which("ffmpeg") is None or which("ffprobe") is None

_REAL_BGM = Path(__file__).parent.parent.parent / "audio_sources" / "music_playurl.mp3"


@pytest.mark.skipif(ffmpeg_missing, reason="本机无 ffmpeg/ffprobe")
async def test_media_to_slideshow_real_ffmpeg(tmp_path):
    from PIL import Image

    from nonebot_plugin_parser.utils import (
        has_audio_stream,
        media_to_slideshow,
        probe_media_duration,
    )
    from nonebot_plugin_parser.utils.media import _probe_image_size

    # 两张不同尺寸的图 → 画布取 max(宽) x max(高) = 400x400, 小图黑边居中
    img1 = tmp_path / "img1.jpg"
    img2 = tmp_path / "img2.jpg"
    Image.new("RGB", (400, 300), "red").save(img1)
    Image.new("RGB", (300, 400), "blue").save(img2)

    out = tmp_path / "slideshow.mp4"
    result = await media_to_slideshow([(img1, "image"), (img2, "image")], _REAL_BGM, out)

    assert result == out
    assert out.exists()

    # 时长 ≈ BGM 16.12s (总长恒等于 BGM; 每图 min(5, 8.06)=5s 循环快切)
    duration = await probe_media_duration(out)
    assert duration is not None
    assert abs(duration - 16.1175) < 1.5, f"时长应 ≈16.1s, 实际 {duration}"

    # BGM 被合入
    assert await has_audio_stream(out), "合成视频应含音频轨"

    # 画布 = 最大宽 x 最大高, 偶数对齐
    assert await _probe_image_size(out) == (400, 400)


@pytest.mark.skipif(ffmpeg_missing, reason="本机无 ffmpeg/ffprobe")
async def test_media_to_slideshow_image_plus_live_video(tmp_path):
    """混排回归: 静态图快切 + 实况视频原速播入同一条视频, 总长=BGM。

    旧行为幻灯片 + 实况各发一条视频 (2026-09-29 线上 4ueJKZQ0tpI)。
    序列: 红图 5s + 绿色视频 3s = 8s 单遍; BGM 14s → 2 遍, 总长 14s。
    """
    from PIL import Image

    from nonebot_plugin_parser.utils import media_to_slideshow, probe_media_duration
    from nonebot_plugin_parser.utils.media import exec_ffmpeg_cmd

    img = tmp_path / "img.jpg"
    Image.new("RGB", (320, 240), "red").save(img)
    vid = tmp_path / "live.mp4"
    await exec_ffmpeg_cmd(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=green:size=320x240:rate=30",
            "-t",
            "3",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            str(vid),
        ]
    )
    bgm = tmp_path / "bgm.wav"
    await exec_ffmpeg_cmd(
        ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=14", str(bgm)]
    )

    out = tmp_path / "mixedav.mp4"
    await media_to_slideshow([(img, "image"), (vid, "video")], bgm, out, per_image=5.0)

    duration = await probe_media_duration(out)
    assert duration is not None, f"总长应=BGM 14s, 实际 {duration}"
    assert abs(duration - 14) < 1.0, f"总长应=BGM 14s, 实际 {duration}"

    # 各段中点抽帧: 2.5s 红图 | 6.5s 绿色视频段 | 10.5s 第二遍红图
    from PIL import Image

    for t, color in ((2.5, (255, 0, 0)), (6.5, (0, 128, 0)), (10.5, (255, 0, 0))):
        frame = tmp_path / f"mv_{t}.bmp"
        await exec_ffmpeg_cmd(
            ["ffmpeg", "-y", "-v", "error", "-ss", f"{t}", "-i", str(out), "-frames:v", "1", str(frame)]
        )
        r, g, b = Image.open(frame).convert("RGB").getpixel((160, 120))
        er, eg, eb = color
        # 三通道逐个断言 (PT018), 差异过大时报出实际值
        assert abs(r - er) < 60, f"{t}s R 通道应接近 {color[0]}, 实际 ({r}, {g}, {b})"
        assert abs(g - eg) < 60, f"{t}s G 通道应接近 {color[1]}, 实际 ({r}, {g}, {b})"
        assert abs(b - eb) < 60, f"{t}s B 通道应接近 {color[2]}, 实际 ({r}, {g}, {b})"


@pytest.mark.skipif(ffmpeg_missing, reason="本机无 ffmpeg/ffprobe")
async def test_media_to_slideshow_mixed_formats_all_present(tmp_path):
    """混编格式(jpeg+webp)轮播: 每张图都必须出现。

    回归 2026-09-29 线上事故: 旧实现用 concat demuxer, 它按首个文件选解码器,
    ffmpeg<6 上 webp 段被当 mjpeg 解码静默丢帧 → 3 图只出 2 图且首图被拉长。
    现实现每段独立输入各自解码, 任何版本 ffmpeg 都不会混。
    """
    from PIL import Image

    from nonebot_plugin_parser.utils import media_to_slideshow
    from nonebot_plugin_parser.utils.media import exec_ffmpeg_cmd, probe_media_duration

    per = 2.0
    colors = [(255, 0, 0), (0, 255, 0), (0, 0, 255)]
    imgs = []
    for i, _ in enumerate(colors):
        p = tmp_path / f"img{i}.{'jpg' if i == 0 else 'webp'}"
        Image.new("RGB", (320, 240), colors[i]).save(p)
        imgs.append(p)

    out = tmp_path / "mixed.mp4"
    await media_to_slideshow([(p, "image") for p in imgs], None, out, per_image=per)
    duration = await probe_media_duration(out)
    assert duration is not None
    assert abs(duration - 3 * per) < 0.5, f"时长应 ≈6s, 实际 {duration}"

    # 每段中点抽帧, 判定中心颜色与对应纯色图一致
    for i in range(3):
        frame = tmp_path / f"frame{i}.bmp"
        await exec_ffmpeg_cmd(
            [
                "ffmpeg",
                "-y",
                "-v",
                "error",
                "-ss",
                f"{i * per + per / 2:.2f}",
                "-i",
                str(out),
                "-frames:v",
                "1",
                str(frame),
            ]
        )
        assert frame.exists(), f"第 {i} 段中点抽不到帧"
        r, g, b = Image.open(frame).convert("RGB").getpixel((160, 120))
        er, eg, eb = colors[i]
        # 三通道逐个断言 (PT018), 差异过大时报出实际值
        assert abs(r - er) < 60, f"第 {i} 段 R 通道应接近 {colors[i][0]}, 实际 ({r}, {g}, {b})"
        assert abs(g - eg) < 60, f"第 {i} 段 G 通道应接近 {colors[i][1]}, 实际 ({r}, {g}, {b})"
        assert abs(b - eb) < 60, f"第 {i} 段 B 通道应接近 {colors[i][2]}, 实际 ({r}, {g}, {b})"


@pytest.mark.skipif(ffmpeg_missing, reason="本机无 ffmpeg/ffprobe")
async def test_media_to_slideshow_bgm_not_truncated(tmp_path):
    """长 BGM 不被截断: 幻灯片总长恒等于 BGM, 图片循环快切。

    回归1: 旧实现 per_image = clamp(BGM/图数, 2, 8), 30s BGM + 2 图被截成
    16s 视频、音频丢一半。回归2: 均摊版每图 15s 太长。现实现每图
    min(5, 30/2)=5s 循环, 总长 30s, 序列 红蓝红蓝... 直到 BGM 结束。
    """
    from PIL import Image

    from nonebot_plugin_parser.utils import (
        media_to_slideshow,
        probe_media_duration,
    )
    from nonebot_plugin_parser.utils.media import exec_ffmpeg_cmd

    img1 = tmp_path / "img1.jpg"
    img2 = tmp_path / "img2.jpg"
    Image.new("RGB", (200, 200), "red").save(img1)
    Image.new("RGB", (200, 200), "blue").save(img2)
    bgm = tmp_path / "bgm.wav"
    await exec_ffmpeg_cmd(
        ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=30", str(bgm)]
    )

    out = tmp_path / "long.mp4"
    await media_to_slideshow([(img1, "image"), (img2, "image")], bgm, out, per_image=5.0)

    duration = await probe_media_duration(out)
    assert duration is not None
    assert duration > 27, f"30s BGM 不应被截断, 实际总长 {duration}s (旧实现为 16s)"

    # 循环快切: 5s/图, 序列 红蓝红蓝...; 各段中点颜色应交替
    from PIL import Image

    expect = [(255, 0, 0), (0, 0, 255), (255, 0, 0)]
    for i, color in enumerate(expect):
        frame = tmp_path / f"cyc{i}.bmp"
        await exec_ffmpeg_cmd(
            ["ffmpeg", "-y", "-v", "error", "-ss", f"{i * 5 + 2.5:.2f}", "-i", str(out), "-frames:v", "1", str(frame)]
        )
        r, g, b = Image.open(frame).convert("RGB").getpixel((100, 100))
        er, eg, eb = color
        # 三通道逐个断言 (PT018), 差异过大时报出实际值
        assert abs(r - er) < 60, f"{i * 5 + 2.5}s R 通道应接近 {color[0]}, 实际 ({r}, {g}, {b})"
        assert abs(g - eg) < 60, f"{i * 5 + 2.5}s G 通道应接近 {color[1]}, 实际 ({r}, {g}, {b})"
        assert abs(b - eb) < 60, f"{i * 5 + 2.5}s B 通道应接近 {color[2]}, 实际 ({r}, {g}, {b})"


@pytest.mark.skipif(ffmpeg_missing, reason="本机无 ffmpeg/ffprobe")
async def test_media_to_slideshow_duration_capped(tmp_path):
    """超长 BGM 只取开头 max_duration 秒 (默认 60s), 控制体积与合成耗时。"""
    from PIL import Image

    from nonebot_plugin_parser.utils import media_to_slideshow, probe_media_duration
    from nonebot_plugin_parser.utils.media import exec_ffmpeg_cmd

    img = tmp_path / "img.jpg"
    Image.new("RGB", (200, 200), "red").save(img)
    bgm = tmp_path / "bgm.wav"
    await exec_ffmpeg_cmd(
        ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=180", str(bgm)]
    )

    out = tmp_path / "capped.mp4"
    await media_to_slideshow([(img, "image")], bgm, out, per_image=5.0, max_duration=60.0)

    duration = await probe_media_duration(out)
    assert duration is not None
    assert abs(duration - 60) < 1.0, f"180s BGM 应截到 60s, 实际 {duration}s"


@pytest.mark.skipif(ffmpeg_missing, reason="本机无 ffmpeg/ffprobe")
async def test_media_to_slideshow_no_audio(tmp_path):
    """无 BGM → 无声视频, 单遍轮播每图 per_image 秒（此处传 3s）。"""
    from PIL import Image

    from nonebot_plugin_parser.utils import (
        has_audio_stream,
        media_to_slideshow,
        probe_media_duration,
    )

    img = tmp_path / "img.jpg"
    Image.new("RGB", (200, 200), "green").save(img)

    out = tmp_path / "silent.mp4"
    await media_to_slideshow([(img, "image")], None, out, per_image=3.0)

    duration = await probe_media_duration(out)
    assert duration is not None
    assert abs(duration - 3.0) < 1.0, f"单图无声应 3s, 实际 {duration}"
    assert not await has_audio_stream(out)


# ---------------------------------------------------------------------------
# 实况照片 BGM 合并: 静音 AAC 轨必须被替换 (2026-09-27 线上事故)
# 抖音实况照片 mp4 带一条 -91dB 全静音 AAC 轨, 旧逻辑 has_audio_stream
# 只查流存在性 → 误判"已含原声"跳过合并, 发出的视频全程无声。
# ---------------------------------------------------------------------------


@pytest.mark.skipif(ffmpeg_missing, reason="本机无 ffmpeg/ffprobe")
async def test_merge_bgm_replaces_silent_track(tmp_path):
    """静音 AAC 轨不算原声: 必须被 BGM 替换, 且 BGM 长于视频时截到视频长。"""
    from nonebot_plugin_parser.utils import media as media_mod
    from nonebot_plugin_parser.utils import (
        has_audio_stream,
        probe_media_duration,
        has_audible_audio_stream,
    )
    from nonebot_plugin_parser.parsers import DouyinParser

    # 3s 视频 + 全静音立体声 AAC (模拟实况照片)
    video = tmp_path / "live.mp4"
    await media_mod.exec_ffmpeg_cmd(
        [
            "ffmpeg",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc=duration=3:size=320x240:rate=10",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=44100:cl=stereo",
            "-c:v",
            "libx264",
            "-c:a",
            "aac",
            "-shortest",
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            str(video),
        ]
    )
    assert await has_audio_stream(video), "前置: 静音轨也是音频流"
    assert not await has_audible_audio_stream(video), "前置: 静音轨应判为不可闻"

    # 10s 可闻 BGM (440Hz 正弦, aac 编码避免构建缺 libmp3lame)
    audio = tmp_path / "bgm.m4a"
    await media_mod.exec_ffmpeg_cmd(
        [
            "ffmpeg",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=10",
            "-c:a",
            "aac",
            str(audio),
        ]
    )

    async def _video() -> Path:
        return video

    async def _bgm() -> Path:
        return audio

    parser = DouyinParser()
    out = await parser._merge_bgm(asyncio.create_task(_video()), asyncio.create_task(_bgm()))

    assert out != video, "静音轨应被合并替换"
    assert out.exists()
    assert await has_audible_audio_stream(out), "合并产物应含可闻音频"
    duration = await probe_media_duration(out)
    assert duration is not None, "合并产物应探出时长"
    assert duration < 5.5, f"BGM(10s) 应被 -shortest 截到视频(3s)长, 实际 {duration}s"
    assert video.exists(), "下载缓存输入不应被删除 (cleanup_inputs=False)"
    assert audio.exists(), "下载缓存输入不应被删除 (cleanup_inputs=False)"

    # 重复解析(缓存命中)走产物快速路径, 不重跑 ffmpeg
    again = await parser._merge_bgm(asyncio.create_task(_video()), asyncio.create_task(_bgm()))
    assert again == out


@pytest.mark.skipif(ffmpeg_missing, reason="本机无 ffmpeg/ffprobe")
async def test_merge_bgm_keeps_audible_track(tmp_path):
    """可闻原声必须保留, 不被 BGM 覆盖。"""
    from nonebot_plugin_parser.utils import media as media_mod
    from nonebot_plugin_parser.utils import has_audible_audio_stream
    from nonebot_plugin_parser.parsers import DouyinParser

    # 3s 视频带 440Hz 可闻音轨 (模拟含原声的实况)
    video = tmp_path / "orig.mp4"
    await media_mod.exec_ffmpeg_cmd(
        [
            "ffmpeg",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc=duration=3:size=320x240:rate=10",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=3",
            "-c:v",
            "libx264",
            "-c:a",
            "aac",
            "-shortest",
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            str(video),
        ]
    )
    assert await has_audible_audio_stream(video)

    audio = tmp_path / "bgm.m4a"
    await media_mod.exec_ffmpeg_cmd(
        [
            "ffmpeg",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=880:duration=10",
            "-c:a",
            "aac",
            str(audio),
        ]
    )

    async def _video() -> Path:
        return video

    async def _bgm() -> Path:
        return audio

    parser = DouyinParser()
    out = await parser._merge_bgm(asyncio.create_task(_video()), asyncio.create_task(_bgm()))
    assert out == video, "可闻原声应跳过合并返回原视频"
    assert not (tmp_path / "orig_bgm.mp4").exists()


async def test_slideshow_timeout_config_default():
    """合成超时默认 90s, 独立于 video_send_timeout(30s)。"""
    from nonebot_plugin_parser.config import pconfig

    assert pconfig.parser_douyin_slideshow_timeout == 90.0
    assert pconfig.douyin_slideshow_timeout == 90.0
    assert pconfig.video_send_timeout == 30


async def test_slideshow_timeout_config_falls_back(monkeypatch):
    """合成超时配 <=0 时回落 video_send_timeout(旧配置兼容)。"""
    from nonebot_plugin_parser.config import pconfig

    monkeypatch.setattr(pconfig, "parser_douyin_slideshow_timeout", 0)
    assert pconfig.douyin_slideshow_timeout == float(pconfig.video_send_timeout)

    monkeypatch.setattr(pconfig, "parser_video_send_timeout", 15)
    assert pconfig.douyin_slideshow_timeout == 15.0
