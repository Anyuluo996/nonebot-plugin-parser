"""知乎视频框处理：框后正文不丢失、问题页回答内视频不再创建孤儿下载任务。

两件事都在 ``parsers/zhihu/util.py`` 的富内容解析里：

1. **框后正文丢失（既有缺陷）**：遍历 ``soup.descendants`` 时对视频框 ``decompose()``
   会截断 ``next_element`` 链，第一个视频框之后的正文全部不产出。
2. **F14**：问题页把前几条高赞回答放进 ``extra["answers"][*]["content"]``，而
   ``ParseResult`` 的通用遍历只枚举图片 —— 回答内的视频此前会取 play_info 并创建
   下载任务，却永不被 await / 发送 / 取消，只空占下载闸门与带宽。现在问题页批量
   拉取时传 ``include_video=False``；单回答页与专栏文章走 graphics 通道，视频照常发送。

全部打桩（fetch / request / 内容工厂），不依赖网络。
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


def _install_fetch(parser, answer_htmls: list[str]) -> None:
    """桩掉 fetch：问题详情接口返回 question，feeds/answers 接口返回给定回答正文。"""
    from nonebot_plugin_parser.parsers.zhihu import feeds

    question = SimpleNamespace(
        title="问题标题",
        updated_time=1700000000,
        visit_count=1,
        answer_count=len(answer_htmls),
        follower_count=3,
        author=SimpleNamespace(name="提问者", avatar_url="", headline=""),
    )

    async def _question_content(_parser):
        return ["问题正文"]

    question.get_content = _question_content
    targets = [
        feeds.FeedAnswerTarget(
            id=str(i),
            content=html,
            voteup_count=100 - i,
            comment_count=0,
            author=feeds.FeedAuthor(name=f"答主{i}"),
        )
        for i, html in enumerate(answer_htmls)
    ]
    resp = SimpleNamespace(data=[SimpleNamespace(target=t) for t in targets])

    async def _fetch(url, _decoder, ext_header=None):
        return question if "/questions/42?" in url else resp

    parser.fetch = _fetch


async def _cancel_all(tasks):
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


# ── 视频框之后的正文不丢失 ──────────────────────────────────────────────


async def test_content_after_video_box_is_not_dropped(monkeypatch):
    """视频框之后的文字、图片、第二个视频框都照常产出；框内嵌的封面图不单独产出。"""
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
    """默认行为：视频框取一次 play_info 并进入 graphics，其余文本 / 图片顺序不变。"""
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


async def test_rich_content_can_skip_video(monkeypatch):
    """include_video=False：不发 play_info、不建视频任务；视频标题与其余内容照常产出。"""
    from nonebot_plugin_parser.parsers.zhihu.util import parse_rich_content

    parser, seen = _parser(monkeypatch)
    items = await parse_rich_content(parser, _VIDEO_HTML, "answer", include_video=False)

    assert seen["play_info_requests"] == 0
    assert seen["video_calls"] == []
    assert [_kind(i) for i in items] == ["先看视频：\n某视频标题\n再看图片：", "image", "完。"]
    assert seen["image_calls"] == ["https://example.com/pic.jpg"]


# ── F14：问题页回答内视频不建下载任务 ──────────────────────────────────


async def test_question_page_answers_contain_no_video(monkeypatch):
    """T-F14-1：问题页回答正文含视频框 → extra["answers"][*]["content"] 中无 VideoContent。"""
    from nonebot_plugin_parser.parsers.data import ImageContent, VideoContent

    parser, seen = _parser(monkeypatch)
    _install_fetch(parser, ["<p>纯文字</p>", _VIDEO_HTML])
    result = await parser._parse_question("42")

    answers = result.extra["answers"]
    assert [a["name"] for a in answers] == ["答主0", "答主1"]
    assert [_kind(i) for i in answers[1]["content"]] == ["先看视频：\n某视频标题\n再看图片：", "image", "完。"]
    assert isinstance(answers[1]["content"][1], ImageContent), "回答内图片照常产出"
    assert not any(isinstance(i, VideoContent) for a in answers for i in a["content"])
    assert seen["video_calls"] == []
    assert seen["play_info_requests"] == 0


async def test_answer_page_still_sends_video(monkeypatch):
    """T-F14-2：单回答页同样 HTML → 视频照常进入 graphics（走正常视频发送通道）。"""
    parser, seen = _parser(monkeypatch)
    _install_fetch(parser, [_VIDEO_HTML])
    try:
        result = await parser._parse_answer("42", "0")
    finally:
        await _cancel_all(seen["tasks"])

    assert seen["video_calls"] == ["https://example.com/v.mp4"]
    assert [_kind(g) for g in result.graphics] == ["先看视频：", "video", "某视频标题\n再看图片：", "image", "完。"]


async def test_question_page_leaves_no_orphan_tasks(monkeypatch):
    """T-F14-3：问题页解析结束后无残留的 pending 下载 Task。"""
    parser, seen = _parser(monkeypatch)
    _install_fetch(parser, [_VIDEO_HTML, _VIDEO_HTML, _VIDEO_HTML])
    before = asyncio.all_tasks()

    result = await parser._parse_question("42")

    assert len(result.extra["answers"]) == 3
    assert seen["tasks"] == [], "回答内视频不应再创建下载任务"
    assert asyncio.all_tasks() - before == set()


async def test_extra_answers_video_is_invisible_to_traversal(monkeypatch):
    """对照（F14 的动因）：回答内若带视频，下载任务不在任何通用遍历范围内 ——
    下载等待 / 缓存判定 / 取消都覆盖不到，只能靠不在该入口建任务来止血。

    若日后通用遍历支持了 extra 内的视频（F14 第 2 步），本用例会失败：届时可去掉
    问题页的 ``include_video=False`` 并改写这条断言。
    """
    from nonebot_plugin_parser.parsers.zhihu import feeds

    parser, seen = _parser(monkeypatch)
    target = feeds.FeedAnswerTarget(id="0", content=_VIDEO_HTML, author=feeds.FeedAuthor(name="答主"))
    try:
        content = await target.get_content(parser)  # 默认形态：视频进 content
        result = parser.result(
            title="t",
            contents=[],
            graphics=[],
            extra={"answers": [{"name": "答主", "content": content}]},
        )

        assert result._has_pending_resources() is False, "缓存判定看不见回答内的视频任务"
        result.cancel_pending_downloads()

        assert len(seen["tasks"]) == 1
        assert not seen["tasks"][0].done(), "取消也回收不到回答内的视频任务"
    finally:
        await _cancel_all(seen["tasks"])
