"""知乎视频框之后的正文不再丢失。

遍历 ``soup.descendants`` 时对视频框 ``decompose()`` 会截断 ``next_element`` 链，
第一个视频框之后的正文全部不产出（此前知乎回答 / 文章里第一个视频之后的内容都不渲染）。

全部打桩（request / 内容工厂），不依赖网络。
nonebot_plugin_parser.* 的 import 放测试函数内部。
"""

import asyncio
from types import SimpleNamespace
from pathlib import Path

# 知乎 RichText 的真实形态：视频框独占一个 <p>，框内带封面图
_VIDEO_HTML = (
    "<p>先看视频：</p>"
    '<p><a class="video-box" data-lens-id="1234567890" data-name="某视频标题" '
    'href="https://www.zhihu.com/zvideo/1234567890">'
    '<div class="video-box-inner"><img src="https://example.com/cover.jpg"></div></a></p>'
    "<p>再看图片：</p>"
    '<img src="https://example.com/pic.jpg" data-original="https://example.com/pic.jpg">'
    "<p>完。</p>"
)

_TWO_VIDEO_HTML = (
    "<p>A</p>"
    '<p><a class="video-box" data-lens-id="1" data-name="V1" href="#">'
    '<img src="https://example.com/c1.jpg"></a></p>'
    "<p>B</p>"
    '<p><a class="video-box" data-lens-id="2" data-name="V2" href="#">'
    '<img src="https://example.com/c2.jpg"></a></p>'
    "<p>C</p>"
)

_PLAY_INFO = {
    "video_play": {
        "playlist": {"mp4": [{"quality": "HD", "url": ["https://example.com/v.mp4"], "duration": 12}]},
        "default_cover": "https://example.com/cover.jpg",
    }
}


def _kind(item) -> str:
    """把 graphics 项映射为 文本原文 / "image" / "video"，便于断言顺序。"""
    from nonebot_plugin_parser.parsers.data import VideoContent

    if isinstance(item, str):
        return item
    return "video" if isinstance(item, VideoContent) else "image"


def _parser(monkeypatch):
    """真实 ZhiHuParser 实例 + 全桩外部依赖；返回 (parser, 观测字典)。

    视频工厂与生产同形：同步工厂，返回带未结算下载 Task 的 VideoContent
    （Task 在用例末尾统一取消）。
    """
    from nonebot_plugin_parser.parsers import ZhiHuParser
    from nonebot_plugin_parser.parsers.data import ImageContent, VideoContent

    parser = ZhiHuParser()
    seen: dict = {"video_calls": [], "image_calls": [], "play_info_requests": 0, "tasks": []}

    async def _request(url, **_kwargs):
        assert "video/play_info" in url, url
        seen["play_info_requests"] += 1
        return SimpleNamespace(json=lambda: _PLAY_INFO)

    def _create_video(url_or_task, cover_url=None, duration=0.0):
        seen["video_calls"].append(url_or_task)
        task = asyncio.create_task(asyncio.sleep(3600))  # 模拟挂在下载闸门上的视频下载
        seen["tasks"].append(task)
        return VideoContent(task, None, duration)

    def _create_image(url_or_task, alt=None):
        seen["image_calls"].append(url_or_task)
        return ImageContent(Path("pic.jpg"), alt=alt)  # 已落盘形态，不产生任务

    monkeypatch.setattr(parser, "request", _request)
    monkeypatch.setattr(parser, "create_video_content", _create_video)
    monkeypatch.setattr(parser, "create_image_content", _create_image)
    return parser, seen


async def _cancel_all(tasks):
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


async def test_content_after_video_box_is_not_dropped(monkeypatch):
    """视频框之后的文字、第二个视频框都照常产出；框内嵌的封面图不单独产出。"""
    from nonebot_plugin_parser.parsers.zhihu.util import parse_rich_content

    parser, seen = _parser(monkeypatch)
    try:
        items = await parse_rich_content(parser, _TWO_VIDEO_HTML, "answer")
    finally:
        await _cancel_all(seen["tasks"])

    # 文本按「遇到媒体项才落一段」聚合：视频标题与紧随其后的文字并成同一段文本
    assert [_kind(i) for i in items] == ["A", "video", "V1\nB", "video", "V2\nC"]
    assert seen["play_info_requests"] == 2
    assert seen["image_calls"] == [], "框内嵌的封面 <img> 属于视频框，不作为正文图片"


async def test_rich_content_keeps_video_by_default(monkeypatch):
    """视频框之后的图片与文字照常产出，顺序不变。"""
    from nonebot_plugin_parser.parsers.zhihu.util import parse_rich_content

    parser, seen = _parser(monkeypatch)
    try:
        items = await parse_rich_content(parser, _VIDEO_HTML, "answer")
    finally:
        await _cancel_all(seen["tasks"])

    assert seen["play_info_requests"] == 1
    assert seen["video_calls"] == ["https://example.com/v.mp4"]
    assert [_kind(i) for i in items] == ["先看视频：", "video", "某视频标题\n再看图片：", "image", "完。"]
    assert seen["image_calls"] == ["https://example.com/pic.jpg"]
