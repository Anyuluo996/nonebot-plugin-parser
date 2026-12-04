"""分层守卫: 用纯 AST 检查包内模块级导入图 (T-F19-4 / T-R8)。

全程不 import 插件本体 —— 只 parse 源码, 收集阶段即可运行, nonebot 未初始化
也不受影响。

三条规则:
① 包内模块级导入图无环。只统计模块顶层的 import/from-import (函数体内的
   懒导入不计入): api/runner.py 顶层导入 matchers、而 matchers 内部按需懒导入
   api 属于刻意的解耦设计, 若把函数级导入也算进来会把这种"包级往返"误判成环;
② parsers/** 模块顶层不得导入 matchers / api / renders (解析层不得反向依赖
   消息层与渲染层);
③ download/** 模块顶层不得导入 parsers (下载层必须保持在中立位置, 供
   parsers 与 matchers 双向使用)。
"""

import ast
from pathlib import Path
from collections.abc import Iterator

REPO_ROOT = Path(__file__).resolve().parents[2]
PKG_DIR = REPO_ROOT / "src" / "nonebot_plugin_parser"
PKG_NAME = "nonebot_plugin_parser"

_BLOCK_STMT_ATTRS = ("body", "orelse", "finalbody")


def _try_types() -> tuple:
    return (ast.Try,) + ((ast.TryStar,) if hasattr(ast, "TryStar") else ())


def _is_type_checking_guard(test: ast.expr) -> bool:
    """识别 ``if TYPE_CHECKING:`` 守卫: 其导入只存在于静态分析, 无运行时依赖。"""
    if isinstance(test, ast.Name):
        return test.id == "TYPE_CHECKING"
    if isinstance(test, ast.Attribute):
        return test.attr == "TYPE_CHECKING"
    return False


def _walk_module_level(stmt: ast.stmt) -> Iterator[ast.stmt]:
    """遍历模块级语句, 产出其中全部 import 节点。

    不下钻函数体 (懒导入是既定架构风格); 类体导入在 import 时即执行, 计入;
    try/except 与分支块内的顶层导入照常计入。
    """
    if isinstance(stmt, (ast.Import, ast.ImportFrom)):
        yield stmt
        return
    if isinstance(stmt, ast.If) and _is_type_checking_guard(stmt.test):
        return
    if isinstance(stmt, ast.ClassDef):
        for sub in stmt.body:
            yield from _walk_module_level(sub)
        return
    if isinstance(stmt, _try_types()) or isinstance(stmt, (ast.With, ast.AsyncWith, ast.For, ast.AsyncFor, ast.While)):
        for attr in _BLOCK_STMT_ATTRS:
            for sub in getattr(stmt, attr, []):
                yield from _walk_module_level(sub)


def _collect_modules() -> dict[str, Path]:
    """包内全部模块: dotted name(包名不带 __init__) -> 文件路径。"""
    modules: dict[str, Path] = {}
    for path in PKG_DIR.rglob("*.py"):
        rel = path.relative_to(PKG_DIR).with_suffix("")
        parts = list(rel.parts)
        if parts[-1] == "__init__":
            parts = parts[:-1] or [""]
        modules[".".join(parts)] = path
    return modules


def _module_pkg(mod_name: str, is_pkg: bool) -> str:
    """模块所属包的 dotted name (相对导入的锚点)。"""
    if is_pkg:
        return mod_name
    return mod_name.rpartition(".")[0]


def _resolve_targets(stmt: ast.stmt, mod_name: str, is_pkg: bool, modules: dict[str, Path]) -> set[str]:
    """把一条 import 语句解析为包内目标 dotted name 集合 (包名即其 __init__ 模块)。"""
    targets: set[str] = set()

    if isinstance(stmt, ast.Import):
        for alias in stmt.names:
            name = alias.name
            if name == PKG_NAME:
                targets.add("")
            elif name.startswith(PKG_NAME + "."):
                targets.add(name[len(PKG_NAME) + 1 :])
        return targets

    # ImportFrom: 先算出 BASE (绝对 dotted name), 再逐个 alias 定位目标模块
    if stmt.level == 0:
        base = stmt.module or ""
        if base != PKG_NAME and not base.startswith(PKG_NAME + "."):
            return set()
        base = base[len(PKG_NAME) + 1 :] if base != PKG_NAME else ""
    else:
        pkg = _module_pkg(mod_name, is_pkg)
        parts = pkg.split(".") if pkg else []
        up = stmt.level - 1
        if up > len(parts):
            return set()  # 相对导入越出包顶 (不该出现), 不产生包内边
        base_parts = parts[: len(parts) - up] if up else parts
        base = ".".join(base_parts)
        if stmt.module:
            base = f"{base}.{stmt.module}" if base else stmt.module

    names = [alias.name for alias in stmt.names if alias.name != "*"]
    for name in names:
        candidate = f"{base}.{name}" if base else name
        if not base:
            # ``from .. import x`` (根包): x 为根下子模块则指向子模块,
            # 否则属性来自根 __init__ ("" 节点)
            targets.add(candidate if candidate in modules else "")
        elif candidate in modules:
            targets.add(candidate)
        elif base in modules:
            # 属性来自 base 模块/包的 __init__
            targets.add(base)
    return targets


def _build_graph() -> tuple[dict[str, set[str]], dict[str, set[str]]]:
    """返回 (邻接表, 各模块的包内目标), 供环检测与分层规则共用。"""
    modules = _collect_modules()
    graph: dict[str, set[str]] = {name: set() for name in modules}
    targets_by_mod: dict[str, set[str]] = {}
    for mod_name, path in modules.items():
        is_pkg = path.name == "__init__.py"
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        mod_targets: set[str] = set()
        for stmt in tree.body:
            for imp in _walk_module_level(stmt):
                mod_targets |= _resolve_targets(imp, mod_name, is_pkg, modules)
        targets_by_mod[mod_name] = mod_targets
        graph[mod_name] = {t for t in mod_targets if t in modules}
    return graph, targets_by_mod


def _find_cycle(graph: dict[str, set[str]]) -> list[str] | None:
    """DFS 找环, 返回环路径 (如 [a, b, a]) 或 None。"""
    WHITE, GRAY, BLACK = 0, 1, 2
    color = dict.fromkeys(graph, WHITE)
    parent: dict[str, str | None] = {}

    for start in graph:
        if color[start] != WHITE:
            continue
        stack = [(start, iter(graph[start]))]
        color[start] = GRAY
        parent[start] = None
        while stack:
            node, it = stack[-1]
            advanced = False
            for nxt in it:
                if nxt not in color:
                    continue
                if color[nxt] == WHITE:
                    color[nxt] = GRAY
                    parent[nxt] = node
                    stack.append((nxt, iter(graph[nxt])))
                    advanced = True
                    break
                if color[nxt] == GRAY:
                    # 回边: 沿 parent 回溯拼出环
                    cycle = [nxt]
                    cur = node
                    while cur is not None and cur != nxt:
                        cycle.append(cur)
                        cur = parent[cur]
                    cycle.append(nxt)
                    return list(reversed(cycle))
            if not advanced:
                color[node] = BLACK
                stack.pop()
    return None


def _is_forbidden_target(target: str, forbidden: tuple[str, ...]) -> bool:
    """目标是禁入层本身或其任一子模块 (如 ``matchers`` / ``api.runner``)。"""
    return any(target == f or target.startswith(f + ".") for f in forbidden)


def _layer_violations(targets_by_mod: dict[str, set[str]], layer: str, forbidden: tuple[str, ...]) -> list[str]:
    """layer/** 模块顶层导入 forbidden 前缀目标即违例。"""
    offenders: list[str] = []
    for mod_name, targets in sorted(targets_by_mod.items()):
        if mod_name != layer and not mod_name.startswith(layer + "."):
            continue
        for target in sorted(targets):
            if _is_forbidden_target(target, forbidden):
                offenders.append(f"{mod_name or '<pkg>'} -> {target or '<pkg>'}")
    return offenders


def test_module_level_import_graph_is_acyclic():
    """规则①: 包内模块级导入图无环。"""
    graph, _ = _build_graph()
    assert len(graph) > 50, f"源码模块收集异常, 仅发现 {len(graph)} 个模块"
    cycle = _find_cycle(graph)
    assert cycle is None, f"模块级导入环: {' -> '.join(PKG_NAME + '.' + m if m else PKG_NAME for m in cycle)}"


def test_parsers_never_import_ui_layers_at_module_level():
    """规则②: parsers/** 模块顶层不得导入 matchers / api / renders。"""
    _, targets_by_mod = _build_graph()
    offenders = _layer_violations(targets_by_mod, "parsers", ("matchers", "api", "renders"))
    assert not offenders, "parsers 层顶层导入违例:\n" + "\n".join(offenders)


def test_download_never_imports_parsers_at_module_level():
    """规则③: download/** 模块顶层不得导入 parsers。"""
    _, targets_by_mod = _build_graph()
    offenders = _layer_violations(targets_by_mod, "download", ("parsers",))
    assert not offenders, "download 层顶层导入违例:\n" + "\n".join(offenders)
