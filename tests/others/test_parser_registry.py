"""F10 / F11 / F12（解析器可用性与结构）行为测试。

- F10 逐个导入隔离：单个解析器模块导入失败只跳过该平台；类定义之后才炸的半成品
  模块被清出注册表；``_QQMUSIC_AVAILABLE`` 真实反映可用性；``get_parser_by_type(None)``
  抛 ValueError；单个解析器实例化失败不拖垮启动钩子；``PARSERS`` 自动派生。
- F11 bilibili_api 配置移位：导入 ``parsers.bilibili`` 不再触碰进程级全局（子进程
  验证）；配置幂等（两次实例化只配置一次）；``should_retry`` 平台策略语义；
  ``parse_retry`` 不再 import bilibili_api。
- F12 注册表下沉：``matchers`` 与 ``parsers.registry`` 的符号是同一对象（re-export）；
  api 包模块级导入图不触达 matchers（与平台开关下沉同一层级约束）。

「某个解析器模块导入失败」在**子进程**里模拟（sys.modules 塞 None 触发真实
ImportError / meta-path loader 在类定义后抛错），不污染本进程其它用例的注册表。
子进程引导与 conftest 同款：nonebot.init + load_from_toml（startup hook 只注册
不执行，实例化类全局不会发生，正好用于验证导入期零副作用）。
"""

import os
import ast
import sys
import inspect
import subprocess
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SRC_ROOT = _REPO_ROOT / "src" / "nonebot_plugin_parser"

_BOOTSTRAP = """
import nonebot
nonebot.init()
nonebot.load_from_toml("pyproject.toml")
"""


def _run_subprocess(code: str) -> str:
    """在子进程里加载插件并执行 code，返回 stdout（非零退出即失败并附全量输出）。"""
    env = os.environ.copy()
    env["PYTHONPATH"] = str(_REPO_ROOT / "src") + os.pathsep + env.get("PYTHONPATH", "")
    env["ENVIRONMENT"] = "dev"
    env["DRIVER"] = "~fastapi"
    env["LOCALSTORE_USE_CWD"] = "true"
    proc = subprocess.run(
        [sys.executable, "-c", _BOOTSTRAP + code],
        cwd=str(_REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=90,
        env=env,
    )
    assert proc.returncode == 0, f"子进程执行失败:\n--- stdout ---\n{proc.stdout}\n--- stderr ---\n{proc.stderr}"
    return proc.stdout


# ── F10: 逐个导入隔离 ──────────────────────────────────────────────


def test_import_failure_skips_only_one_platform():
    """某解析器模块导入抛异常：其余解析器仍注册，_FAILED_PARSERS 有记录（T-F10-1）。"""
    code = """
import sys
# sys.modules 里的 None 会让 import 抛真实 ImportError（"halted; None in sys.modules"）
sys.modules["nonebot_plugin_parser.parsers.zzz_boom"] = None
import nonebot_plugin_parser.parsers as pp
from nonebot_plugin_parser.parsers.base import BaseParser

cls = pp._import_parser("zzz_boom", "ZzzBoomParser")
assert cls is None, "导入失败应返回 None 哨兵"
assert "zzz_boom" in pp._FAILED_PARSERS, pp._FAILED_PARSERS
assert "halted" in pp._FAILED_PARSERS["zzz_boom"], pp._FAILED_PARSERS

names = {c.__name__ for c in BaseParser.get_all_subclass()}
assert "NGAParser" in names and "BilibiliParser" in names and "DouyinParser" in names, (
    "单个平台导入失败不应连累其余解析器注册"
)
print("SUBPROCESS_OK")
"""
    assert "SUBPROCESS_OK" in _run_subprocess(code)


def test_half_baked_class_removed_from_registry():
    """模块在类定义之后才抛异常：该类不出现在注册表（T-F10-2）。"""
    code = """
import importlib.abc
import importlib.util
import sys

_CODE = '''
from nonebot_plugin_parser.parsers.base import BaseParser, Platform, PlatformEnum
class HalfBaked(BaseParser):
    platform = Platform(name=PlatformEnum.NGA, display_name="半成品测试")
raise RuntimeError("模块级初始化在类定义之后才炸")
'''


class _BoomAfterClassLoader(importlib.abc.Loader):
    def create_module(self, spec):
        return None  # 使用默认模块对象（__name__ 即目标模块名，保证 __module__ 正确）

    def exec_module(self, module):
        exec(_CODE, module.__dict__)


class _Finder(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "nonebot_plugin_parser.parsers.zzz_half":
            return importlib.util.spec_from_loader(fullname, _BoomAfterClassLoader())
        return None


sys.meta_path.insert(0, _Finder())
import nonebot_plugin_parser.parsers as pp
from nonebot_plugin_parser.parsers.base import BaseParser

cls = pp._import_parser("zzz_half", "HalfBakedParser")
assert cls is None
assert "zzz_half" in pp._FAILED_PARSERS
assert not any(c.__name__ == "HalfBaked" for c in BaseParser.get_all_subclass()), (
    "半成品类必须被 unregister_module 清出注册表"
)
assert any(c.__name__ == "NGAParser" for c in BaseParser.get_all_subclass())
print("SUBPROCESS_OK")
"""
    assert "SUBPROCESS_OK" in _run_subprocess(code)


def test_unregister_module_matches_by_module_prefix():
    """unregister_module 按模块路径前缀清理：精确命中与子模块前缀都覆盖。"""
    from nonebot_plugin_parser.parsers.base import Platform, BaseParser, PlatformEnum

    class HalfBaked(BaseParser):  # 定义即注册，正是要模拟的半成品
        platform = Platform(name=PlatformEnum.NGA, display_name="半成品")

    # 模拟"类属于某失败模块的子模块"形态（__module__ 可写，直接改到子模块名）
    HalfBaked.__module__ = __name__ + ".sub"

    assert HalfBaked in BaseParser.get_all_subclass()
    try:
        BaseParser.unregister_module(__name__)
        assert HalfBaked not in BaseParser.get_all_subclass()
        # 真实解析器不受误伤
        assert any(c.__name__ == "NGAParser" for c in BaseParser.get_all_subclass())
    finally:
        # 防断言失败时泄漏注册表（xdist 同进程后续用例共用）
        BaseParser.unregister_module(__name__)


def test_register_instances_skips_failing_init(monkeypatch):
    """单个解析器 __init__ 抛异常：只跳过该平台，启动钩子不抛（T-F10-3）。"""
    from nonebot_plugin_parser.parsers import registry as reg
    from nonebot_plugin_parser.parsers.base import Platform, BaseParser, PlatformEnum, handle

    class GoodStub(BaseParser):
        _abstract_parser = True
        platform = Platform(name=PlatformEnum.DOUYIN, display_name="好桩")
        init_calls = 0

        def __init__(self):
            GoodStub.init_calls += 1
            super().__init__()

        @handle("goodstub", r"goodstub\.example/\w+")
        async def _parse(self, searched): ...

    class BoomStub(BaseParser):
        _abstract_parser = True
        platform = Platform(name=PlatformEnum.NGA, display_name="炸桩")

        def __init__(self):
            raise RuntimeError("凭据文件损坏")

    # 不触碰真实注册表：stub 不注册（_abstract_parser），注册表来源整个替换。
    # 经类对象访问（非实例）时类属性函数不绑定 self，直接用无参 lambda
    monkeypatch.setattr(BaseParser, "get_all_subclass", lambda: [BoomStub, GoodStub])
    monkeypatch.setattr(reg, "KEYWORD_PARSER_MAP", {})
    monkeypatch.setattr(reg, "_INSTANCES_REGISTERED", False)
    monkeypatch.setattr(reg, "_INSTANTIATED_CLASSES", [])

    result = reg.register_parser_instances()

    assert GoodStub in result
    assert BoomStub not in result
    assert list(reg.KEYWORD_PARSER_MAP.values())
    assert all(isinstance(p, GoodStub) for p in reg.KEYWORD_PARSER_MAP.values())
    assert GoodStub.init_calls == 1

    # 幂等：重复调用不重新实例化，返回上次结果
    assert reg.register_parser_instances() is result
    assert GoodStub.init_calls == 1


def test_get_parser_by_type_none_raises_value_error():
    """get_parser_by_type(None) 抛 ValueError（T-F10-4）；matchers re-export 同一函数。"""
    import nonebot_plugin_parser.matchers as m
    from nonebot_plugin_parser.parsers.registry import get_parser_by_type

    with pytest.raises(ValueError, match="解析器不可用"):
        get_parser_by_type(None)
    assert m.get_parser_by_type is get_parser_by_type


def test_qqmusic_available_reflects_real_availability():
    """_QQMUSIC_AVAILABLE = 类导入成功 且 qqmusic_api 包可导入（不再恒真）。"""
    from nonebot_plugin_parser.utils import is_module_available
    from nonebot_plugin_parser.parsers import _QQMUSIC_AVAILABLE, QQMusicParser

    assert _QQMUSIC_AVAILABLE == (QQMusicParser is not None and is_module_available("qqmusic_api"))


def test_check_parser_imports_reports_failed_modules(monkeypatch):
    """启动检查泛化：_FAILED_PARSERS 非空时汇总打 ERROR，不抛异常。"""
    from nonebot import logger

    import nonebot_plugin_parser.parsers as pp
    from nonebot_plugin_parser import _check_parser_imports

    records: list[str] = []
    sink_id = logger.add(lambda msg: records.append(str(msg)), level="ERROR")
    monkeypatch.setattr(pp, "_FAILED_PARSERS", {"zzz_boom": "RuntimeError: boom"})
    try:
        _check_parser_imports()  # 不应抛
    finally:
        logger.remove(sink_id)

    assert any("zzz_boom" in r and "导入失败" in r for r in records), records


# ── F11: bilibili_api 配置移位 + should_retry 下沉 ─────────────────


def test_bilibili_config_not_applied_on_import():
    """未实例化 BilibiliParser 前 import parsers.bilibili：不触碰进程级全局（T-F11-1）。"""
    code = """
import nonebot_plugin_parser.parsers.bilibili as b
import bilibili_api.utils.network as n

assert b._BILI_API_CONFIGURED is False, "导入期不应执行 _configure_bili_api"
assert n.get_bili_ticket is not b._safe_get_bili_ticket, "导入期不应 monkeypatch get_bili_ticket"
print("SUBPROCESS_OK")
"""
    assert "SUBPROCESS_OK" in _run_subprocess(code)


def test_configure_bili_api_idempotent(monkeypatch):
    """实例化两次，进程级配置只执行一次（T-F11-2）。"""
    import nonebot_plugin_parser.parsers.bilibili as bili_mod

    monkeypatch.setattr(bili_mod, "_BILI_API_CONFIGURED", False)
    calls: list[object] = []
    real_select_client = bili_mod.select_client

    def counting_select_client(*args, **kwargs):
        calls.append(args)
        return real_select_client(*args, **kwargs)

    monkeypatch.setattr(bili_mod, "select_client", counting_select_client)

    p1 = bili_mod.BilibiliParser()
    p2 = bili_mod.BilibiliParser()

    assert len(calls) == 1, "配置必须幂等（两次实例化只配置一次）"
    assert bili_mod._BILI_API_CONFIGURED is True
    assert p1.headers
    assert p2.headers


def test_should_retry_platform_strategy():
    """BaseParser 默认重试；BilibiliParser 仅 -352 返回 False（T-F11-3 语义半边）。"""
    from bilibili_api.exceptions import ResponseCodeException

    from nonebot_plugin_parser.parsers import BilibiliParser
    from nonebot_plugin_parser.parsers.base import BaseParser

    assert BaseParser.should_retry(RuntimeError("任意异常")) is True
    assert BaseParser.should_retry(ResponseCodeException(-352, "-352")) is True

    assert BilibiliParser.should_retry(ResponseCodeException(-352, "-352")) is False
    assert BilibiliParser.should_retry(ResponseCodeException(-490, "雪崩")) is True
    assert BilibiliParser.should_retry(RuntimeError("网络抖动")) is True


def test_parse_retry_module_no_bilibili_api_import():
    """parse_retry 不再 import bilibili_api：平台知识已下沉 should_retry（T-F11-3）。"""
    import nonebot_plugin_parser.parse_retry as pr

    src = inspect.getsource(pr)
    assert "bilibili_api" not in src, "横切重试层不得 import 平台 SDK"
    assert not hasattr(pr, "ResponseCodeException")


# ── F12: 注册表下沉 ────────────────────────────────────────────────


def test_registry_reexport_is_same_object():
    """matchers 命名空间的注册表符号与 parsers.registry 是同一对象（T-F12-1）。"""
    import nonebot_plugin_parser.matchers as m
    import nonebot_plugin_parser.parsers.registry as reg

    assert m.KEYWORD_PARSER_MAP is reg.KEYWORD_PARSER_MAP
    assert m.get_parser is reg.get_parser
    assert m.get_parser_by_type is reg.get_parser_by_type
    assert m.find_parser_for_url is reg.find_parser_for_url


def test_parsers_auto_derived_from_registry():
    """PARSERS 由 BaseParser._registry 自动派生，无手工登记（T-F12-3 / T-F10-5）。"""
    import nonebot_plugin_parser.parsers as pp
    from nonebot_plugin_parser.download import YTDLP_DOWNLOADER
    from nonebot_plugin_parser.parsers.base import BaseParser

    derived = {str(c.platform.name): c for c in BaseParser.get_all_subclass()}
    assert pp.PARSERS == derived

    # 基线规模: 全依赖齐备时 26 个平台（yt-dlp 缺失则 tiktok/youtube 自然缺席）
    expected = 26 if YTDLP_DOWNLOADER is not None else 24
    assert len(pp.PARSERS) == expected, sorted(pp.PARSERS)

    src = inspect.getsource(pp)
    assert 'PARSERS["' not in src, "不允许手工登记 PARSERS 条目"


_PLUGIN_PREFIX = "nonebot_plugin_parser"


def _top_level_plugin_imports(tree: ast.Module, module_name: str) -> list[str]:
    """收集模块体顶层（函数/类定义之外，跳过 TYPE_CHECKING 守卫块）import 的
    nonebot_plugin_parser 内部模块名。函数级懒导入是本库的既有模式，不算模块级依赖。
    """
    found: list[str] = []

    def _is_type_checking(test: ast.expr) -> bool:
        if isinstance(test, ast.Name):
            return test.id == "TYPE_CHECKING"
        if isinstance(test, ast.Attribute):
            return test.attr == "TYPE_CHECKING"
        return False

    def _collect_from(node: ast.ImportFrom) -> None:
        package_parts = module_name.split(".")
        level = node.level or 0
        if level:
            anchor = package_parts[: len(package_parts) - (level - 1)]
            base = anchor + (node.module.split(".") if node.module else [])
        else:
            base = node.module.split(".") if node.module else []
        if not base or base[0] != _PLUGIN_PREFIX:
            return
        if node.module is None:  # from . import x, y —— 别名即子模块
            for alias in node.names:
                found.append(".".join([*base, alias.name]))
        else:
            found.append(".".join(base))

    def _walk(node: ast.AST) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            if isinstance(child, ast.If) and _is_type_checking(child.test):
                continue
            if isinstance(child, ast.Import):
                for alias in child.names:
                    found.append(alias.name)
            elif isinstance(child, ast.ImportFrom):
                _collect_from(child)
            _walk(child)

    _walk(tree)
    return found


def _module_file(module: str) -> Path | None:
    rel = module.split(".")[1:]  # 去掉包名前缀
    base = _SRC_ROOT.joinpath(*rel)
    if (base / "__init__.py").is_file():
        return base / "__init__.py"
    py = base.with_suffix(".py")
    return py if py.is_file() else None


def test_api_module_level_import_graph_has_no_matchers():
    """api 包模块级导入图不触达 matchers（T-F12-2: 注册表下沉后 api 只依赖 registry）。

    以 api 包全部模块为根，沿**模块级**（非函数级懒导入）plugin 内部导入 BFS；
    matchers 是触发层，api 任何模块在模块级依赖它都算层级违规。
    """
    api_modules = ["nonebot_plugin_parser.api"]
    for p in (_SRC_ROOT / "api").glob("*.py"):
        if p.stem != "__init__":
            api_modules.append(f"nonebot_plugin_parser.api.{p.stem}")

    seen: set[str] = set()
    queue = list(api_modules)
    while queue:
        mod = queue.pop()
        if mod in seen:
            continue
        seen.add(mod)
        path = _module_file(mod)
        if path is None:
            continue
        for dep in _top_level_plugin_imports(ast.parse(path.read_text(encoding="utf-8")), mod):
            assert not dep.startswith(f"{_PLUGIN_PREFIX}.matchers"), f"api 模块级导入触达 matchers: {mod} -> {dep}"
            if dep.startswith(_PLUGIN_PREFIX) and dep not in seen:
                queue.append(dep)
