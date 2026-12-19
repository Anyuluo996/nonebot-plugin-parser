from typing import Any
from typing_extensions import override

from nonebot import logger, require

from .base import MAX_LONG_IMAGE_HEIGHT, UniHelper, UniMessage, ParseResult, ImageRenderer

# 优先用 htmlrender（容器/默认渲染栈已安装），回退到 htmlkit
try:
    require("nonebot_plugin_htmlrender")
    from nonebot_plugin_htmlrender import template_to_pic as _template_to_pic

    _BACKEND = "htmlrender"
except Exception:  # pragma: no cover - 依赖可选
    try:
        require("nonebot_plugin_htmlkit")
        from nonebot_plugin_htmlkit import template_to_pic as _template_to_pic

        _BACKEND = "htmlkit"
    except Exception:
        _template_to_pic = None  # type: ignore[assignment]
        _BACKEND = None
        logger.warning("贴吧渲染器: htmlrender 与 htmlkit 均不可用，将无法渲染长图")


class Renderer(ImageRenderer):
    """贴吧帖子流渲染器：主楼 + 前 4 楼回复渲染为一张长图。

    用 tieba.html.jinja 模板，因为贴吧帖子是多楼层结构，
    ParseResult 单作者模型放不下，回复楼层在 result.extra["posts"] 里。
    """

    @override
    async def render_image(self, result: ParseResult) -> bytes:
        if _template_to_pic is None:
            raise RuntimeError("贴吧渲染器: 无可用的 template_to_pic 后端 (htmlrender/htmlkit)")

        # 回复楼层图片（extra["posts"].images / avatar）需在模板渲染前下完，
        # 否则 template_to_pic 访问 .path_uri 时还是 Task，取不到本地路径。
        # 仅等图片资源(img_only), 不等视频 — 视频由 render_contents 独立发送。
        await result.ensure_downloads_complete(img_only=True)

        from . import resources

        default_avatar = resources.DEFAULT_AVATAR_PATH.as_uri()
        # 系统字体优先: 这三个帖子流模板沿用系统指定的中文字体, 缺失时才落到内置字体
        fonts = resources.font_styles(system_fonts_first=True)

        if _BACKEND == "htmlrender":
            return await _template_to_pic(
                template_path=str(self.templates_dir),
                template_name="tieba.html.jinja",
                templates={
                    "result": result,
                    "default_avatar": default_avatar,
                    **fonts,
                },
                pages={"viewport": {"width": 720, "height": 100}},  # type: ignore[call-arg]
            )
        else:
            return await _template_to_pic(
                self.templates_dir.as_posix(),
                "tieba.html.jinja",
                templates={
                    "result": result,
                    "default_avatar": default_avatar,
                    **fonts,
                },
            )

    @override
    async def render_messages(self, result: ParseResult):
        """贴吧的文字与图片已全部渲染进长图（主楼 graphics + 回复楼层 images），

        不再把 graphics 当消息二次发出；但 ``result.contents``（主楼/楼层视频）
        画不进长图，必须走内容通道单独发送 —— ``ImageRenderer.render_contents``
        会临时清空 graphics 复用基类分发逻辑，不会重复发文字/图片。
        长图切片逻辑（MAX_LONG_IMAGE_HEIGHT）复用基类 ImageRenderer._split_long_image。
        单图直接发送；多图（≥2 张）合并转发，避免逐条刷屏。
        """
        image_seg, image_raw = await self.cache_or_render_image(result)

        slices = await self._split_long_image(image_raw)
        if len(slices) > 1:
            logger.debug(f"贴吧长图切片: {len(slices)} 张 (每张 ≤{MAX_LONG_IMAGE_HEIGHT}px)")

        url_text = ""
        if self.append_url:
            urls = (result.display_url, result.repost_display_url)
            url_text = "\n".join(url for url in urls if url)

        if len(slices) == 1:
            # 单图：直接发送（URL 追加为文本）
            msg: UniMessage[Any] = UniMessage(image_seg)
            if url_text:
                msg += url_text
            yield msg
        else:
            # 多图：合并转发，URL 作为末尾文本节点；节点超批大小时拆成多张卡片
            segs = await self._slice_segs(slices)
            nodes: list[Any] = list(segs)
            if url_text:
                nodes.append(url_text)
            for ref in UniHelper.construct_forward_messages(nodes):
                yield UniMessage(ref)

        # 视频（主楼 + 前几楼）在长图之外单独发送
        async for message in self.render_contents(result):
            yield message
