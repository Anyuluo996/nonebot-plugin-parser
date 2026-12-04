"""第三方许可声明守卫: 仓库内必须存在 GPL 全文与第三方声明, README 有对应小节。

背景: `parsers/douyin/_abogus.py` 是 GPL-3.0 来源代码, 随 MIT 许可的本包分发,
仓库内必须随附 GPL-3.0 全文并声明各第三方来源。
"""

from pathlib import Path

REPO_ROOT = Path(__file__).parent.parent.parent


def test_gpl_licence_text_exists() -> None:
    gpl = REPO_ROOT / "LICENSES" / "GPL-3.0.txt"
    assert gpl.is_file(), "缺少 LICENSES/GPL-3.0.txt (GPL-3.0 全文)"
    text = gpl.read_text(encoding="utf-8")
    # 逐字文本的起止标志, 与 gnu.org 发布的版本一致
    assert text.startswith("                    GNU GENERAL PUBLIC LICENSE")
    assert "Version 3, 29 June 2007" in text
    assert text.rstrip().endswith(
        "<https://www.gnu.org/licenses/why-not-lgpl.html>."
    )


def test_third_party_notices_mentions_abogus() -> None:
    notices = REPO_ROOT / "THIRD_PARTY_NOTICES.md"
    assert notices.is_file(), "缺少 THIRD_PARTY_NOTICES.md"
    content = notices.read_text(encoding="utf-8")
    assert "_abogus" in content
    assert "GPL-3.0" in content


def test_readme_has_licence_section() -> None:
    readme = REPO_ROOT / "README.md"
    content = readme.read_text(encoding="utf-8")
    assert "许可与第三方声明" in content
    assert "THIRD_PARTY_NOTICES.md" in content
