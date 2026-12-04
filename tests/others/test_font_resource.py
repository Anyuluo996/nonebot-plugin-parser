"""内置默认字体资源检查。

覆盖: 文件存在、PIL 可加载并渲染、OFL 许可文件、内嵌名称的出处引用与
RFN(Reserved Font Name)合规。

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
