"""仓库卫生守卫: 把 AGENTS.md 中可机械强化的条款转为可执行测试。

覆盖四类此前只存在于散文指令中的约束:
1. 公开发布内容约束(私有网段标识/凭据模式) — 原为本地脚本, 现入库为 CI 检查
2. 日志库约定(禁标准库 logging, 统一 nonebot.logger)
3. 调试脚本纪律(tests/ 根目录 test_*.py 白名单, 防新增 CI 外测试)
4. Conventional Commits(CI 传基线 SHA 时查整个 PR 范围, 本地只查 HEAD)

违例词表使用运行时拼接构造, 避免检测词本身进入公开文本。
"""

import os
import re
from pathlib import Path

REPO_ROOT = Path(__file__).parent.parent.parent
SRC_DIR = REPO_ROOT / "src"

# 扫描范围: 公开发布的主体内容(源码/测试/文档/CI 配置/部署资产)
_SCAN_ROOTS = [
    SRC_DIR,
    REPO_ROOT / "tests",
    REPO_ROOT / "docs",
    REPO_ROOT / "deploy",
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


def _host_pattern() -> str:
    """主机代号交替正则, 带词边界: 不命中更长 ASCII 标识符的子串(如变量名)。

    手写 lookahead/lookbehind 而非 \\b: 部分术语以汉字结尾, \\b 在「ASCII 字符
    与汉字」相邻处不成立(两者均为 \\w), 用 \\b 会让「代号后紧跟汉字」的写法漏检。
    """
    alt = "|".join(re.escape(h) for h in _private_hosts())
    return rf"(?<![A-Za-z0-9_])(?:{alt})(?![A-Za-z0-9_])"


def _forbidden_patterns() -> dict[str, str]:
    """禁模式: 说明 -> 正则。"""
    return {
        "内网 IP 段(部署网段)": r"10\.126\.126\.\d+",
        "内网主机代号": _host_pattern(),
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
        f"tests/ 根目录出现新的 test_*.py(CI 不收集): {sorted(unexpected)}; 正式测试请放 tests/others|parsers|renders/"
    )


# ---------------------------------------------------------------- Commit 规范
# 非合并提交的规范: 类型前缀 + 空格 + 非空描述; release 自动提交走 release: 例外
_CONVENTIONAL_RE = re.compile(
    r"^(?:(?:feat|fix|refactor|chore|docs|test|perf|build|ci|style|revert|release)"
    r"(?:\([^)]+\))?: \S|release: bump version)"
)
# 本地只查 HEAD 时沿用旧行为: Merge 开头的提交名也放行(合并提交由 CI 范围检查豁免)
_HEAD_SUBJECT_RE = re.compile(r"^Merge |" + _CONVENTIONAL_RE.pattern)
_ZERO_SHA_RE = re.compile(r"^0{40}$")


def _git_subjects(base: str) -> list[tuple[bool, str]]:
    """返回 base..HEAD 范围内全部 (是否合并提交, subject)。"""
    import subprocess

    out = subprocess.run(
        ["git", "log", "--format=%P|%s", f"{base}..HEAD"],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
        check=True,
    ).stdout
    commits: list[tuple[bool, str]] = []
    for line in out.splitlines():
        if not line.strip():
            continue
        parents, _, subject = line.partition("|")
        commits.append((len(parents.split()) >= 2, subject))
    return commits


def test_commit_subjects_are_conventional():
    """提交信息符合 Conventional Commits。

    CI 传入基线 SHA(PR 事件=base, push 事件=before)时校验 PR 范围 base..HEAD
    的全部提交; Merge 例外只给真正的合并提交(双亲及以上), 普通提交即使以
    "Merge " 开头也不放行。本地没有基线变量时跳过范围检查, 只查 HEAD
    (沿用旧行为, 含 Merge 开头放行)。
    """
    baseline = os.environ.get("PR_BASE_SHA", "")
    in_ci = os.environ.get("GITHUB_ACTIONS") == "true"
    if in_ci and baseline and not _ZERO_SHA_RE.match(baseline):
        import subprocess

        try:
            commits = _git_subjects(baseline)
        except subprocess.CalledProcessError:
            # 基线提交不在本地(浅克隆 / force-push 抹掉了 before): 退回只查 HEAD
            commits = []
        if commits:
            offenders = [s for is_merge, s in commits if not is_merge and not _CONVENTIONAL_RE.match(s)]
            assert not offenders, f"PR 范围内 {len(offenders)} 个非合并提交不符合规范: {offenders!r}"
            return

    import subprocess

    subject = subprocess.run(
        ["git", "log", "-1", "--format=%s"],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
        check=True,
    ).stdout.strip()
    assert _HEAD_SUBJECT_RE.match(subject), f"commit message 不符合规范: {subject!r}"


# ---------------------------------------------------------------- 文档与配置对齐
def test_readme_documents_all_config_fields():
    """README 配置表覆盖 Config 全部 parser_* 字段(防文档与代码漂移)。"""
    import ast

    src = (REPO_ROOT / "src" / "nonebot_plugin_parser" / "config.py").read_text(encoding="utf-8")
    fields: list[str] = []
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, ast.ClassDef) and node.name == "Config":
            for stmt in node.body:
                if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                    name = stmt.target.id
                    if name.startswith("parser_"):
                        fields.append(name)
    assert fields, "config.py 未解析到任何 parser_* 字段, 解析逻辑失效"
    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    missing = [f for f in fields if not re.search(rf"^\s*{re.escape(f)}\s*=", readme, re.MULTILINE)]
    assert not missing, f"README 缺少配置项说明: {missing}"


# ---------------------------------------------------------------- .gitignore 锚定
def test_gitignore_top_level_dirs_are_anchored():
    """.gitignore 的 localstorage 与本地脚本目录必须锚定仓库根。

    不锚定的 ``cache``/``data``/``config`` 会把任意深度下同名文件(如
    ``src/.../data/`` 静态资源目录)一并忽略, 静默吞掉未来入库的文件。
    """
    lines = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    for anchored in ("/cache", "/data", "/config", "/scripts/"):
        assert anchored in lines, f".gitignore 缺少锚定模式 {anchored!r}(被改回未锚定形式?)"
