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
        logger.warning("NGA 渲染器: htmlrender 与 htmlkit 均不可用，将无法渲染长图")


class Renderer(ImageRenderer):
    """NGA 帖子流渲染器：主楼 + 前 4 楼回复渲染为一张长图。

    用 nga.html.jinja 模板而非通用 card.html.jinja，因为 NGA 帖子是多楼层结构，
    ParseResult 单作者模型放不下，回复楼层在 result.extra["posts"] 里。
    优先复用已安装的 htmlrender 浏览器栈，避免额外依赖。
    """

    @override
    async def render_image(self, result: ParseResult) -> bytes:
        if _template_to_pic is None:
            raise RuntimeError("NGA 渲染器: 无可用的 template_to_pic 后端 (htmlrender/htmlkit)")

        # 回复楼层图片（extra["posts"].images）与主楼图片一样，需在模板渲染前下完，
        # 否则 template_to_pic 访问 .path_uri 时还是 Task，取不到本地路径。
        # 仅等图片资源(img_only), 不等视频 — 视频由 render_contents 独立发送。
        await result.ensure_downloads_complete(img_only=True)

        from . import resources

        default_avatar = resources.DEFAULT_AVATAR_PATH.as_uri()
        # 系统字体优先: 这三个帖子流模板沿用系统指定的中文字体, 缺失时才落到内置字体
        fonts = resources.font_styles(system_fonts_first=True)

        if _BACKEND == "htmlrender":
            # htmlrender: 关键字参数，支持 pages（viewport 宽度影响渲染）
            return await _template_to_pic(
                template_path=str(self.templates_dir),
                template_name="nga.html.jinja",
                templates={
                    "result": result,
                    "default_avatar": default_avatar,
                    **fonts,
                },
                pages={"viewport": {"width": 720, "height": 100}},  # type: ignore[call-arg]
            )
        else:
            # htmlkit: 位置参数 (template_path, template_name, templates=)
            return await _template_to_pic(
                self.templates_dir.as_posix(),
                "nga.html.jinja",
                templates={
                    "result": result,
                    "default_avatar": default_avatar,
                    **fonts,
                },
            )

    @override
    async def render_messages(self, result: ParseResult):
        """NGA 文字与图片已全部渲染进长图（主楼 graphics + 回复楼 images），

        不再调用 render_contents 重复发送，避免主楼内容以文字消息二次发出。
        长图切片逻辑（MAX_LONG_IMAGE_HEIGHT）复用基类 ImageRenderer._split_long_image。
        单图直接发送；多图（≥2 张）合并转发，避免逐条刷屏。
        合并转发发送失败时由 matcher 自动降级为逐条发送。
        """
        image_raw = await self.render_image(result)
        slices = await self._split_long_image(image_raw)
        if len(slices) > 1:
            logger.debug(f"NGA 长图切片: {len(slices)} 张 (每张 ≤{MAX_LONG_IMAGE_HEIGHT}px)")

        urls = (result.display_url, result.repost_display_url) if self.append_url else ()
        url_text = "\n".join(url for url in urls if url)
        segs = await self._slice_segs(slices)

        if len(segs) == 1:
            # 单图：直接发送（URL 追加为文本）
            msg: UniMessage = UniMessage(segs[0])
            if url_text:
                msg += url_text
            yield msg
        else:
            # 多图：合并转发，URL 作为末尾文本节点；节点超批大小时拆成多张卡片
            nodes: list = list(segs)
            if url_text:
                nodes.append(url_text)
            for ref in UniHelper.construct_forward_messages(nodes):
                yield UniMessage(ref)
