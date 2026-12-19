from pathlib import Path

RESOURCES_DIR = Path(__file__).parent
"""默认资源目录"""
DEFAULT_FONT_PATH = RESOURCES_DIR / "SourceHanSansSC-Subset.otf"
"""默认字体文件路径"""
DEFAULT_EMOJI_FONT_PATH = RESOURCES_DIR / "NotoColorEmoji-COLRv1.ttf"
"""默认 emoji 字体: Noto Color Emoji (COLRv1 矢量版)

模板的 emoji 字形不靠系统字体回退 —— 系统装了什么字体、fontconfig 怎么排序都不可控:
容器里带单色字形的字体可能排在彩色 emoji 字体之前 (emoji 画成线框), 系统 emoji 字体
版本旧时新 emoji 没有任何字体覆盖 (画成方框)。"""
DEFAULT_AVATAR_PATH = RESOURCES_DIR / "avatar.png"
"""默认头像文件路径"""
DEFAULT_VIDEO_BUTTON_PATH = RESOURCES_DIR / "play.png"
"""默认视频播放按钮文件路径"""

_SYSTEM_FONT_FAMILIES = '"Noto Sans SC", "PingFang SC", "Microsoft YaHei"'
"""模板原名指定的系统中文字体"""

_EMOJI_TEXT_CODEPOINTS = frozenset(" #*0123456789")
"""emoji 字体 cmap 里的普通字符 (空格与键帽基底), 只该由文本字体提供"""

_EMOJI_UNICODE_RANGE = (
    "U+00A9, U+00AE, U+200D, U+203C-2BFF, U+3030, U+303D, U+3297, U+3299, U+1F000-1FAFF, U+E0000-FEFFF"
)
"""emoji 字体认领的码位 = 它的 cmap 去掉 ``_EMOJI_TEXT_CODEPOINTS`` (测试钉住两者一致)

限定范围后, 即便文本字体文件存在却加载失败 (字体链上 emoji 字体排到了最前),
数字与 ``#`` ``*`` 也会越过 emoji 字体落到后面的字体, 不会被画成 1.24em 宽的键帽。"""

_EMOJI_KEYCAP_UNICODE_RANGE = "U+0023, U+002A, U+0030-0039, U+20E3"
"""键帽序列 (数字 / ``#`` / ``*`` + FE0F + U+20E3) 用的第二张 face 的范围: 同一份 emoji 字体

它认领数字, 所以必须排在字体链最末 —— 普通数字先被文本字体或通用字体取走, 只有彩色
键帽序列 (前面的字体都给不出) 才落到它; 否则键帽只能靠系统 emoji 字体。"""


def _font_face(family: str, path: Path, fmt: str, unicode_range: str | None = None) -> str:
    face = f"@font-face {{ font-family: '{family}'; src: url('{path.as_uri()}') format('{fmt}');"
    if unicode_range:
        face += f" unicode-range: {unicode_range};"
    return face + " }"


def font_styles(*, system_fonts_first: bool = False) -> dict[str, str]:
    """模板的字体样式, 展开进模板上下文: ``font_faces`` 是 ``@font-face`` 声明,
    ``font_family`` 是 ``font-family`` 字体链。文件不存在时对应字体自动从链上去掉。

    字体链即优先级, emoji 字体必须排在文本字体之后: 它也认领 © ® ™ 与一批文本 / emoji
    两用码位 (``☀`` ``♥`` 等), 排在前面会抢在这些普通字符的文本字形之前。
    所以文本字体不可用时不下发 emoji 字体。键帽序列用的第二张 face 排在链尾
    (见 ``_EMOJI_KEYCAP_UNICODE_RANGE``)。

    ``system_fonts_first``: 系统中文字体排在内置文本字体之前 (系统有指定字体就沿用,
    没有才落到内置字体); 否则内置文本字体优先。
    """
    from ...config import pconfig

    font = pconfig.custom_font or DEFAULT_FONT_PATH
    text_font = font if font.exists() else None
    emoji_font = DEFAULT_EMOJI_FONT_PATH if text_font is not None and DEFAULT_EMOJI_FONT_PATH.exists() else None

    faces: list[str] = []
    chain: list[str] = []
    if system_fonts_first:
        chain.append(_SYSTEM_FONT_FAMILIES)
    if text_font is not None:
        faces.append(_font_face("CustomFont", text_font, "opentype"))
        chain.append("'CustomFont'")
    if emoji_font is not None:
        faces.append(_font_face("EmojiFont", emoji_font, "truetype", _EMOJI_UNICODE_RANGE))
        faces.append(_font_face("EmojiKeycapFont", emoji_font, "truetype", _EMOJI_KEYCAP_UNICODE_RANGE))
        chain.append("'EmojiFont'")
    if not system_fonts_first:
        chain.append(_SYSTEM_FONT_FAMILIES)
    chain.append("system-ui, sans-serif")
    if emoji_font is not None:
        chain.append("'EmojiKeycapFont'")  # 必须在通用字体之后, 见 _EMOJI_KEYCAP_UNICODE_RANGE
    return {"font_faces": "\n".join(faces), "font_family": ", ".join(chain)}
