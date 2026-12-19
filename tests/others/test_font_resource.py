"""内置字体资源检查。

覆盖: 默认文本字体 (文件存在、PIL 可加载并渲染、OFL 许可文件、内嵌名称的出处引用与
RFN(Reserved Font Name)合规)、内置 emoji 字体 (COLR v1、新 emoji 码位覆盖、许可)
与模板字体链的顺序不变量 (emoji 字体必须排在文本字体之后)。

RFN 背景: 内置字体是 Adobe Source Han Sans SC 2.005 Regular 的子集。子集化
属于 OFL 定义的 Modified Version, 保留字体名 `Source` 不得再出现在主字体名
(字体菜单名)中, 因此子集改名为 `Parsans SC`; 对上游的出处引用(Source Han
Sans SC / 思源黑体)保留在 description / version 字段与 OFL.txt 中。
"""

import struct
from pathlib import Path

# 顶层不 import nonebot_plugin_parser(测试函数内再 import)。
from PIL import ImageFont

_RENDER_SAMPLE = "中文标题テスト한국어"
REPO_ROOT = Path(__file__).parent.parent.parent


def _read_name_records(path: Path) -> dict[int, str]:
    """直接解析 sfnt name 表的 Windows(3,1)记录, 不依赖 fontTools。

    Returns: nameID -> 字符串(同 ID 多语言只保留第一个)。
    """
    data = path.read_bytes()
    num_tables = struct.unpack_from(">H", data, 4)[0]
    name_off = 0
    for i in range(num_tables):
        rec = 12 + i * 16
        if data[rec : rec + 4] == b"name":
            name_off = struct.unpack_from(">I", data, rec + 8)[0]
            break
    assert name_off, "name 表不存在"
    count, string_off = struct.unpack_from(">HH", data, name_off + 2)
    out: dict[int, str] = {}
    for i in range(count):
        rec = name_off + 6 + i * 12
        pid, eid, _lid, nid, length, offset = struct.unpack_from(">6H", data, rec)
        if (pid, eid) != (3, 1):
            continue
        start = name_off + string_off + offset
        out.setdefault(nid, data[start : start + length].decode("utf-16-be"))
    return out


def test_default_font_path_points_to_real_file():
    from nonebot_plugin_parser.renders import resources

    path = resources.DEFAULT_FONT_PATH
    assert path.parent == resources.RESOURCES_DIR
    assert path.is_file(), f"{path} 不存在"


def test_font_loads_in_pil_and_renders():
    from nonebot_plugin_parser.renders import resources

    font = ImageFont.truetype(str(resources.DEFAULT_FONT_PATH), 24)
    mask = font.getmask(_RENDER_SAMPLE)
    assert mask.getbbox() is not None

    # CommonRenderer 按 cjk_width=size 等宽估算排版, CJK 字形进宽必须一致
    widths = {font.getlength(ch) for ch in "中文标题测试"}
    assert len(widths) == 1, f"CJK 字形宽度不一致: {widths}"


def test_font_embeds_upstream_reference_and_rfn_safe_family():
    from nonebot_plugin_parser.renders import resources

    records = _read_name_records(resources.DEFAULT_FONT_PATH)

    # 字体菜单名不得使用保留名 `Source`, 也不得使用其对应中文名(思源)
    family = records[1]
    assert "Source" not in family
    assert "思源" not in family

    # 出处引用保留在内嵌名称(description/version 等字段)中
    embedded = "\n".join(records.values())
    assert "Source Han Sans SC" in embedded
    assert "思源" in embedded


def test_ofl_license_file_present():
    from nonebot_plugin_parser.renders import resources

    ofl_path = resources.RESOURCES_DIR / "OFL.txt"
    assert ofl_path.is_file()
    text = ofl_path.read_text(encoding="utf-8")
    assert "SIL OPEN FONT LICENSE Version 1.1" in text
    assert "Reserved Font" in text
    assert "Adobe" in text


# ---------------------------------------------------------------- 内置 emoji 字体
# 模板的 emoji 字形不靠系统字体回退: 容器里单色字形字体可能排在彩色 emoji 字体之前
# (emoji 画成线框), 系统 emoji 字体版本旧时新 emoji 没有字体覆盖 (画成方框)。


def _read_table(data: bytes, tag: bytes) -> bytes:
    """按 sfnt 表目录取出一张表的原始字节。"""
    num_tables = struct.unpack_from(">H", data, 4)[0]
    for i in range(num_tables):
        rec = 12 + i * 16
        if data[rec : rec + 4] == tag:
            offset, length = struct.unpack_from(">II", data, rec + 8)
            return data[offset : offset + length]
    raise AssertionError(f"{tag!r} 表不存在")


def _cmap_codepoints(data: bytes) -> set[int]:
    """cmap 里映射到非零字形的码位 (取 format 12 分段表, emoji 都在辅助平面)。"""
    cmap = _read_table(data, b"cmap")
    codepoints: set[int] = set()
    num_tables = struct.unpack_from(">H", cmap, 2)[0]
    for i in range(num_tables):
        _platform_id, _encoding_id, offset = struct.unpack_from(">HHI", cmap, 4 + i * 8)
        if struct.unpack_from(">H", cmap, offset)[0] != 12:
            continue
        num_groups = struct.unpack_from(">I", cmap, offset + 12)[0]
        for g in range(num_groups):
            start, end, glyph = struct.unpack_from(">III", cmap, offset + 16 + g * 12)
            if glyph:
                codepoints.update(range(start, end + 1))
    return codepoints


def test_emoji_font_path_points_to_real_file():
    from nonebot_plugin_parser.renders import resources

    path = resources.DEFAULT_EMOJI_FONT_PATH
    assert path.parent == resources.RESOURCES_DIR
    assert path.is_file(), f"{path} 不存在"


def test_emoji_font_is_colr_v1_and_covers_recent_emoji():
    """矢量彩色字体 (COLR v1), 且覆盖到近年的新 emoji —— 换成旧版本字体时这里会红。"""
    from nonebot_plugin_parser.renders import resources

    data = resources.DEFAULT_EMOJI_FONT_PATH.read_bytes()
    assert data[:4] == b"\x00\x01\x00\x00", "不是 TrueType/OpenType 字体"
    assert struct.unpack_from(">H", _read_table(data, b"COLR"))[0] == 1, "COLR 版本不是 1"
    assert b"CPAL" in data

    codepoints = _cmap_codepoints(data)
    covered = {
        "U+1F600 表情": 0x1F600,
        "U+1F431 动物": 0x1F431,
        "U+1FAE0 Emoji 14.0": 0x1FAE0,
        "U+1FAE2 Emoji 14.0": 0x1FAE2,
        "U+1F6DD Emoji 14.0": 0x1F6DD,
        "U+1FA89 Emoji 15.0": 0x1FA89,
        "U+1F1E8 国旗区域指示符": 0x1F1E8,
        "U+1F3FD 肤色": 0x1F3FD,
        "U+2764 文本/emoji 两用码位": 0x2764,
        "U+200D ZWJ": 0x200D,
        "U+20E3 键帽": 0x20E3,
    }
    missing = [name for name, cp in covered.items() if cp not in codepoints]
    assert not missing, f"内置 emoji 字体缺码位: {missing}"


def test_emoji_font_license_and_embedded_name():
    from nonebot_plugin_parser.renders import resources

    ofl_path = resources.RESOURCES_DIR / "OFL-NotoColorEmoji.txt"
    assert ofl_path.is_file()
    text = ofl_path.read_text(encoding="utf-8")
    assert "SIL OPEN FONT LICENSE Version 1.1" in text
    assert "Google" in text

    records = _read_name_records(resources.DEFAULT_EMOJI_FONT_PATH)
    assert records[1] == "Noto Color Emoji"
    assert "SIL Open Font License" in records[13]


# ---------------------------------------------------------------- 模板字体链


def _families(font_family: str) -> list[str]:
    return [part.strip() for part in font_family.split(",")]


def _parse_unicode_range(value: str) -> list[tuple[int, int]]:
    ranges: list[tuple[int, int]] = []
    for part in value.split(","):
        start, _, end = part.strip().removeprefix("U+").partition("-")
        ranges.append((int(start, 16), int(end or start, 16)))
    return ranges


def test_font_styles_puts_emoji_font_after_text_font():
    from nonebot_plugin_parser.renders import resources

    styles = resources.font_styles()
    assert _families(styles["font_family"]) == [
        "'CustomFont'",
        "'EmojiFont'",
        '"Noto Sans SC"',
        '"PingFang SC"',
        '"Microsoft YaHei"',
        "system-ui",
        "sans-serif",
        "'EmojiKeycapFont'",
    ]
    text_face, emoji_face, keycap_face = styles["font_faces"].split("\n")
    text_uri = resources.DEFAULT_FONT_PATH.as_uri()
    emoji_uri = resources.DEFAULT_EMOJI_FONT_PATH.as_uri()
    assert text_face == f"@font-face {{ font-family: 'CustomFont'; src: url('{text_uri}') format('opentype'); }}"
    assert emoji_face == (
        f"@font-face {{ font-family: 'EmojiFont'; src: url('{emoji_uri}') "
        f"format('truetype'); unicode-range: {resources._EMOJI_UNICODE_RANGE}; }}"
    )
    assert keycap_face == (
        f"@font-face {{ font-family: 'EmojiKeycapFont'; src: url('{emoji_uri}') "
        f"format('truetype'); unicode-range: {resources._EMOJI_KEYCAP_UNICODE_RANGE}; }}"
    )


def test_font_styles_system_fonts_first_keeps_named_fonts_ahead():
    from nonebot_plugin_parser.renders import resources

    assert _families(resources.font_styles(system_fonts_first=True)["font_family"]) == [
        '"Noto Sans SC"',
        '"PingFang SC"',
        '"Microsoft YaHei"',
        "'CustomFont'",
        "'EmojiFont'",
        "system-ui",
        "sans-serif",
        "'EmojiKeycapFont'",
    ]


def test_emoji_unicode_range_is_font_cmap_minus_plain_characters():
    """unicode-range 必须恰好是「字体 cmap 去掉普通字符」: 漏了码位, 那个 emoji 就用不上内置字体;
    多了数字 / # / *, 文本字体加载失败时它们会被画成 1.24em 宽的键帽。"""
    from nonebot_plugin_parser.renders import resources

    codepoints = _cmap_codepoints(resources.DEFAULT_EMOJI_FONT_PATH.read_bytes())
    plain = {ord(char) for char in resources._EMOJI_TEXT_CODEPOINTS}
    assert plain <= codepoints, "字体里已没有这些普通字符, 排除名单该清理"
    ranges = _parse_unicode_range(resources._EMOJI_UNICODE_RANGE)

    outside = sorted(f"U+{cp:04X}" for cp in codepoints - plain if not any(lo <= cp <= hi for lo, hi in ranges))
    assert not outside, f"unicode-range 漏了字体里的码位: {outside}"
    leaked = sorted(f"U+{cp:04X}" for cp in plain if any(lo <= cp <= hi for lo, hi in ranges))
    assert not leaked, f"unicode-range 不该包含普通字符: {leaked}"

    # 键帽 face 是同一份字体的第二张 face: 只认领主 face 排除掉的数字 / # / * 与键帽组合符,
    # 所以普通数字永远先被前面的字体取走
    keycap_ranges = _parse_unicode_range(resources._EMOJI_KEYCAP_UNICODE_RANGE)
    keycap_codepoints = {cp for cp in codepoints if any(lo <= cp <= hi for lo, hi in keycap_ranges)}
    assert keycap_codepoints == (plain - {0x20}) | {0x20E3}


def test_emoji_font_is_unmodified_upstream_build():
    """与 THIRD_PARTY_NOTICES.md 声明的「原样分发未作修改」对账: 字体被替换或损坏时这里会红。"""
    import hashlib

    from nonebot_plugin_parser.renders import resources

    digest = hashlib.sha256(resources.DEFAULT_EMOJI_FONT_PATH.read_bytes()).hexdigest()
    assert digest == "b8e25ea68db82f9e4d0aee921f4420be2be39887bd5c893a2ad98710531f9d0c"
    assert digest in (REPO_ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")


def test_font_styles_uses_custom_font_when_configured(monkeypatch, tmp_path):
    from nonebot_plugin_parser import config
    from nonebot_plugin_parser.config import pconfig
    from nonebot_plugin_parser.renders import resources

    custom = tmp_path / "my-font.ttf"
    custom.write_bytes(b"\x00\x01\x00\x00")
    monkeypatch.setattr(config, "_config_dir", tmp_path)
    monkeypatch.setattr(pconfig, "parser_custom_font", custom.name)

    styles = resources.font_styles()
    assert f"src: url('{custom.as_uri()}')" in styles["font_faces"]
    assert resources.DEFAULT_FONT_PATH.as_uri() not in styles["font_faces"]
    assert _families(styles["font_family"]) == [
        "'CustomFont'",
        "'EmojiFont'",
        '"Noto Sans SC"',
        '"PingFang SC"',
        '"Microsoft YaHei"',
        "system-ui",
        "sans-serif",
        "'EmojiKeycapFont'",
    ]


def test_font_styles_drops_emoji_font_without_text_font(monkeypatch, tmp_path):
    """emoji 字体也认领 © ® ™ 与一批文本 / emoji 两用码位, 前面没有文本字体时不下发,
    否则这些字符的文本字形会被它抢走。"""
    from nonebot_plugin_parser.config import pconfig
    from nonebot_plugin_parser.renders import resources

    monkeypatch.setattr(pconfig, "parser_custom_font", None)
    monkeypatch.setattr(resources, "DEFAULT_FONT_PATH", tmp_path / "missing.otf")

    styles = resources.font_styles()
    assert styles["font_faces"] == ""
    assert _families(styles["font_family"]) == [
        '"Noto Sans SC"',
        '"PingFang SC"',
        '"Microsoft YaHei"',
        "system-ui",
        "sans-serif",
    ]


def test_font_styles_drops_emoji_font_when_file_missing(monkeypatch, tmp_path):
    from nonebot_plugin_parser.renders import resources

    monkeypatch.setattr(resources, "DEFAULT_EMOJI_FONT_PATH", tmp_path / "missing-emoji.ttf")

    styles = resources.font_styles()
    assert styles["font_faces"].startswith("@font-face { font-family: 'CustomFont';")
    assert "EmojiFont" not in styles["font_faces"]
    assert _families(styles["font_family"]) == [
        "'CustomFont'",
        '"Noto Sans SC"',
        '"PingFang SC"',
        '"Microsoft YaHei"',
        "system-ui",
        "sans-serif",
    ]
