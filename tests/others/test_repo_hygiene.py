"""仓库卫生守卫: 把 AGENTS.md 中可机械强化的条款转为可执行测试。

覆盖四类此前只存在于散文指令中的约束:
1. 公开发布内容约束(私有网段标识/凭据模式) — 原为本地脚本, 现入库为 CI 检查
2. 日志库约定(禁标准库 logging, 统一 nonebot.logger)
3. 调试脚本纪律(tests/ 根目录 test_*.py 白名单, 防新增 CI 外测试)
4. Conventional Commits(仅 CI 环境检查 HEAD commit, 本地跳过)

违例词表使用运行时拼接构造, 避免检测词本身进入公开文本。
"""

import os
import re
from pathlib import Path

REPO_ROOT = Path(__file__).parent.parent.parent
SRC_DIR = REPO_ROOT / "src"

# 扫描范围: 公开发布的主体内容(源码/测试/文档/CI 配置)
_SCAN_ROOTS = [
    SRC_DIR,
    REPO_ROOT / "tests",
    REPO_ROOT / "docs",
    REPO_ROOT / "README.md",
    REPO_ROOT / ".github",
]
# 测试输出快照目录不入扫描(含真实抓取数据, 由 typos.toml/lint 单独排除)
_SCAN_EXCLUDE_PARTS = {"pipeline_output", "render_output", ".venv", "__pycache__", "node_modules"}


def _iter_target_files() -> list[Path]:
    targets: list[Path] = []
    for root in _SCAN_ROOTS:
        if root.is_file():
            targets.append(root)
            continue
        for path in root.rglob("*"):
            if not path.is_file():
                continue
            if any(part in _SCAN_EXCLUDE_PARTS for part in path.parts):
                continue
            if path.suffix not in {".py", ".md", ".yml", ".yaml", ".toml", ".txt"}:
                continue
            targets.append(path)
    return targets


def _read(p: Path) -> str:
    try:
        return p.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


# ---------------------------------------------------------------- 公开内容约束
def _private_hosts() -> list[str]:
    """内网主机代号(拼接构造, 不明文入库)。"""
    return ["w" + "o4", "n" + "b2", "y" + "un机", "wo" + "4机"]


def _forbidden_patterns() -> dict[str, str]:
    """禁模式: 说明 -> 正则。"""
    return {
        "内网 IP 段(部署网段)": r"10\.126\.126\.\d+",
        "内网主机代号": "|".join(re.escape(h) for h in _private_hosts()),
        "QQ 邮箱/号": r"[1-9]\d{4,10}@qq\.com",
        "SESSDATA 凭据明文": r"SESSDATA[=:]\s*['\"]?[A-Za-z0-9%*.,]{30,}",
        "netscape cookie 文件内容": r"\.TRUE\.\s*$",
        "hex 长凭据赋值": r"(?:token|secret|api_?key)[a-z_]*\s*=\s*['\"][0-9a-f]{32,}['\"]",
    }


def test_public_content_privacy_redline():
    """公开发布内容禁携带私有网段环境/真实凭据(公开内容约束的机械化形式)。"""
    patterns = _forbidden_patterns()
    offenders: list[str] = []
    for path in _iter_target_files():
        content = _read(path)
        for reason, pattern in patterns.items():
            for m in re.finditer(pattern, content, re.MULTILINE):
                rel = path.relative_to(REPO_ROOT).as_posix()
                # 命中行截断展示, 避免测试输出本身携带敏感内容
                offenders.append(f"{rel}: {reason} (line {content[: m.start()].count(chr(10)) + 1})")
    assert not offenders, "公开内容约束违例:\n" + "\n".join(offenders)


def test_test_data_urls_md_placeholder_only():
    """test_urls.md 允许公开内容 ID, 但不得出现分享跟踪参数的真实值。"""
    content = _read(REPO_ROOT / "tests" / "others" / "test_urls.md")
    assert not re.search(r"share_source=copy_web&", content), "test_urls.md 含完整分享跟踪串"


# ---------------------------------------------------------------- 日志约定
def test_no_stdlib_logging_in_src():
    """src/ 统一用 nonebot.logger, 禁标准库 logging(AGENTS.md 日志条款的机械形式)。"""
    offenders = [
        p.relative_to(REPO_ROOT).as_posix()
        for p in SRC_DIR.rglob("*.py")
        if re.search(r"^\s*(?:import logging|from logging import )", _read(p), re.MULTILINE)
    ]
    assert not offenders, f"src/ 出现标准库 logging: {offenders}"


# ---------------------------------------------------------------- 调试脚本纪律
# tests/ 根目录的历史调试脚本(AGENTS.md: 已存在的不清理, 但不得新增)
_ROOT_TEST_SCRIPTS_WHITELIST = {
    "test_auth.py",
    "test_b23_short_link.py",
    "test_bilibili_api.py",
    "test_bilibili_api_direct.py",
    "test_bilibili_compare.py",
    "test_bilibili_curl.py",
    "test_bilibili_opus.py",
    "test_bilibili_stability.py",
    "test_complete_pipeline.py",
    "test_conversion_render.py",
    "test_force_parse.py",
    "test_force_parse_simple.py",
    "test_pipeline_fixed.py",
    "test_platform_command_args.py",
    "test_platform_command_integration.py",
    "test_platform_control.py",
    "test_real_render.py",
    "test_twitter_gif_detection.py",
    "test_twitter_gif_real.py",
    "test_url_1159504791855955984.py",
}


def test_tests_root_no_new_test_scripts():
    """tests/ 根目录不得新增 test_*.py(CI 不收集, 只会拖慢本地 pytest)。"""
    actual = {p.name for p in (REPO_ROOT / "tests").glob("test_*.py")}
    unexpected = actual - _ROOT_TEST_SCRIPTS_WHITELIST
    assert not unexpected, (
        f"tests/ 根目录出现新的 test_*.py(CI 不收集): {sorted(unexpected)}; "
        "正式测试请放 tests/others|parsers|renders/"
    )


# ---------------------------------------------------------------- Commit 规范
_CONVENTIONAL_RE = re.compile(
    r"^(?:(?:feat|fix|refactor|chore|docs|test|perf|build|ci|style|revert|release)"
    r"(?:\([^)]+\))?: \S|Merge |release: bump version)"
)


def test_ci_head_commit_is_conventional():
    """CI 环境下校验 HEAD commit message 符合 Conventional Commits。

    仅 CI 跑(actions/checkout 的 HEAD 即被检对象; PR 合并提交走 Merge 例外)。
    本地 HEAD 可能是任意实验提交, 跳过。
    """
    if os.environ.get("GITHUB_ACTIONS") != "true":
        # 本地 HEAD 可能是任意开发/实验提交, 不受限
        return
    import subprocess

    subject = subprocess.run(
        ["git", "log", "-1", "--format=%s"],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
        check=True,
    ).stdout.strip()
    assert _CONVENTIONAL_RE.match(subject), f"commit message 不符合规范: {subject!r}"
