"""模板字体链与知乎回答正文的回归 (只渲染 Jinja / 打桩 template_to_pic, 不起浏览器)。

字体链由 ``resources.font_styles()`` 统一生成, 模板与渲染器只负责原样传递; 这里钉住
三件事: 四张模板的 ``font-family`` 顺序 (emoji 字体必须排在文本字体之后 —— 它也认领
© ® ™ 与一批文本 / emoji 两用码位, 排在前面会抢了这些字符的文本字形)、三个帖子流
渲染器确实按「系统字体优先」取字体链、知乎回答正文能画出来。
"""

from types import SimpleNamespace

import pytest


def _render(name: str, **ctx) -> str:
    from jinja2 import Environment, FileSystemLoader

    from nonebot_plugin_parser.renders.resources import RESOURCES_DIR

    env = Environment(loader=FileSystemLoader(str(RESOURCES_DIR.parent / "templates")))
    return env.get_template(name).render(**ctx)


def _body_font_family(html: str) -> list[str]:
    """body 规则里的 font-family 链, 按声明顺序拆开。"""
    start = html.index("body {")
    rule = html[start : html.index("}", start)]
    value = rule.split("font-family:", 1)[1].split(";", 1)[0]
    return [part.strip() for part in value.split(",")]


def _result(parser, **extra):
    return parser.result(
        author=parser.create_author("猫🐱先生", None),
        contents=[],
        url="https://example.com/post/1",
        title="标题🫠",
        text="正文",
        extra=extra,
    )


class _CaptureTemplate:
    """``_template_to_pic`` 替身: 只记录收到的模板上下文 (htmlrender 关键字 / htmlkit 位置
    两种调用形态下 ``templates`` 都是关键字参数), 不起浏览器。"""

    def __init__(self):
        self.templates: dict | None = None

    async def __call__(self, *args, **kwargs):
        self.templates = kwargs["templates"]
        return b"\x89PNG"


def test_card_template_font_chain_puts_emoji_font_after_text_font():
    from nonebot_plugin_parser.parsers import DouyinParser
    from nonebot_plugin_parser.renders import resources

    result = _result(DouyinParser())
    html = _render(
        "card.html.jinja", result=result, logo=None, play_button="file:///play.png", **resources.font_styles()
    )

    assert "@font-face { font-family: 'EmojiFont';" in html
    assert html.count("@font-face") == 3  # 文本字体 + emoji 字体 + 键帽 face
    assert _body_font_family(html) == [
        "'CustomFont'",
        "'EmojiFont'",
        '"Noto Sans SC"',
        '"PingFang SC"',
        '"Microsoft YaHei"',
        "system-ui",
        "sans-serif",
        "'EmojiKeycapFont'",
    ]


def test_card_template_renders_without_font_keys():
    """别的调用方 (如直接调 template_to_pic 的测试) 不传字体键: 模板照常出图, 只是退回浏览器默认字体。"""
    from nonebot_plugin_parser.parsers import DouyinParser

    html = _render("card.html.jinja", result=_result(DouyinParser()), logo=None, play_button="file:///play.png")

    assert "@font-face" not in html
    assert "font-family: ;" in html


@pytest.mark.parametrize("template", ["nga.html.jinja", "tieba.html.jinja", "zhihu.html.jinja"])
def test_thread_templates_keep_named_fonts_then_bundled_fonts(template):
    """帖子流模板沿用系统指定的中文字体, 内置文本字体与 emoji 字体排在其后。"""
    from nonebot_plugin_parser.parsers import DouyinParser
    from nonebot_plugin_parser.renders import resources

    result = _result(DouyinParser())
    html = _render(
        template, result=result, default_avatar="file:///avatar.png", **resources.font_styles(system_fonts_first=True)
    )

    assert "@font-face { font-family: 'EmojiFont';" in html
    assert _body_font_family(html) == [
        '"Noto Sans SC"',
        '"PingFang SC"',
        '"Microsoft YaHei"',
        "'CustomFont'",
        "'EmojiFont'",
        "system-ui",
        "sans-serif",
        "'EmojiKeycapFont'",
    ]


@pytest.mark.parametrize("module_name", ["nga", "tieba", "zhihu"])
async def test_thread_renderers_pass_system_first_font_chain(module_name, monkeypatch):
    """渲染器层: 三个帖子流渲染器必须用 system_fonts_first 取字体链 (漏掉这个参数模板层不会报错)。"""
    import importlib

    from nonebot_plugin_parser.parsers import DouyinParser
    from nonebot_plugin_parser.renders import resources

    renderer_module = importlib.import_module(f"nonebot_plugin_parser.renders.{module_name}")
    if getattr(renderer_module, "_template_to_pic", None) is None:
        pytest.skip("无 template_to_pic 后端 (htmlrender / htmlkit 均未安装)")
    capture = _CaptureTemplate()
    monkeypatch.setattr(renderer_module, "_template_to_pic", capture)

    parser = DouyinParser()
    # 知乎只对问题页 (extra["answers"] 非空) 走专用模板
    result = _result(parser, answers=[{"name": "答主", "content": []}], posts=[])
    await renderer_module.Renderer().render_image(result)

    assert capture.templates is not None
    expected = resources.font_styles(system_fonts_first=True)
    assert capture.templates["font_family"] == expected["font_family"]
    assert capture.templates["font_faces"] == expected["font_faces"]
    # 钉住「系统字体优先」而不是默认顺序: 默认顺序是内置文本字体打头
    assert capture.templates["font_family"].split(",")[0].strip() == '"Noto Sans SC"'


def _zhihu_html(parser, answers: list[dict]) -> str:
    from nonebot_plugin_parser.renders import resources

    return _render(
        "zhihu.html.jinja",
        result=_result(parser, answers=answers),
        default_avatar="file:///avatar.png",
        **resources.font_styles(system_fonts_first=True),
    )


def test_zhihu_template_renders_answer_text():
    """回归: 回答正文曾被画成「仅图片或无文字内容」—— Jinja 循环里置的标志位出不了循环作用域。"""
    from nonebot_plugin_parser.parsers import DouyinParser

    parser = DouyinParser()
    image = SimpleNamespace(path_uri="file:///a.png")
    answer = {"name": "答主🫠", "headline": "", "avatar": None, "voteup": 12, "content": ["第一段正文", image]}
    html = _zhihu_html(parser, [answer])

    assert "答主🫠" in html, "回答作者名原样输出"
    assert "<p>第一段正文</p>" in html
    assert "仅图片或无文字内容" not in html
    # 图文混排: 图片仍从原始 content 取
    assert '<img src="file:///a.png" alt="image" />' in html

    # 只有图片的回答显示占位, 图片照常输出
    html = _zhihu_html(parser, [{**answer, "content": [image]}])
    assert "仅图片或无文字内容" in html
    assert '<img src="file:///a.png" alt="image" />' in html
