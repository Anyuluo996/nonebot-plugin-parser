"""parser_handler 的旁路钩子（F13）。

主流程与旁路功能（聊天记录 / 跨机结果缓存）经 :class:`matchers.hooks.ParseHooks` 解耦。
这里钉住三件事：

- 结构约束（T-F13-3）：``parser_handler`` ≤ 100 行，且主流程不再直接 import api 包 /
  ``rcache_link`` —— 旁路调用只能经钩子（防回归：再往主流程里内联旁路代码）；
  api 包的导入必须留在钩子方法内部（启动顺序敏感，见 hooks 模块注释）；
- 钩子的异常口径与重构前各调用点一致：重放探测 / 零发出清场 / 种缓存整体吞异常，
  聊天记录函数直调（它们自身吞异常）；各阶段写入聊天行的 status / error_kind 不变；
- 组合器按注册顺序调用，先建聊天行再重放（重放以聊天行为物化目录）。

逐分支的行为对照见 test_handler_replay_branch.py / test_send_phase.py /
test_semantic_exception_branch.py。nonebot_plugin_parser.* 的 import 放测试函数内部。
"""

import ast
import inspect
import textwrap
from pathlib import Path

import pytest

_MAINFLOW_FUNCS = (
    "parser_handler",
    "_precheck",
    "_lookup_result",
    "_replay_cached",
    "_parse",
    "_handle_send_error",
    "_handle_semantic_error",
    "_handle_failure",
)

_PHASES = (
    "on_start",
    "try_replay",
    "on_replay_sent",
    "abandon_replay",
    "on_send_error",
    "on_success",
    "on_delivered",
    "on_tip",
    "on_failure",
)


def _fn_ast(fn) -> ast.stmt:
    """函数源码 → AST（已去掉缩进），返回该函数定义节点。"""
    return ast.parse(textwrap.dedent(inspect.getsource(fn))).body[0]


def _is_bypass(node: ast.Import | ast.ImportFrom) -> bool:
    """指向 api 包或 rcache_link 的导入（旁路功能的实现入口）。"""
    if isinstance(node, ast.Import):
        return False
    return node.module is not None and (
        node.module.startswith("..api") or node.module == ".rcache_link" or node.module.startswith(".rcache_link.")
    )


def _imports_inside(node: ast.AST) -> list[str]:
    return [ast.unparse(sub) for sub in ast.walk(node) if isinstance(sub, (ast.Import, ast.ImportFrom))]


# ── T-F13-3：结构约束 ─────────────────────────────────────────────────


def test_parser_handler_is_small():
    """parser_handler 行数 ≤ 100（含签名与文档串）。"""
    from nonebot_plugin_parser import matchers

    fn = _fn_ast(matchers.parser_handler)
    assert isinstance(fn, ast.AsyncFunctionDef)
    assert fn.name == "parser_handler"
    assert fn.end_lineno - fn.lineno + 1 <= 100, "T-F13-3: parser_handler 不得超过 100 行"


def test_main_flow_has_no_inlined_imports():
    """主流程各函数内不得出现任何 import：旁路调用只经 HOOKS。"""
    from nonebot_plugin_parser import matchers

    offenders = {
        name: imports for name in _MAINFLOW_FUNCS if (imports := _imports_inside(_fn_ast(getattr(matchers, name))))
    }
    assert offenders == {}, f"主流程函数内联了 import: {offenders}"


def test_bypass_imports_live_only_inside_hook_methods():
    """api 包 / rcache_link 的导入只出现在 hooks 模块的方法体内部（懒导入）；
    matchers/__init__.py 与 hooks 模块顶层都不得引入。"""
    from nonebot_plugin_parser import matchers
    from nonebot_plugin_parser.matchers import hooks

    for module in (matchers, hooks):
        tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
        top_level = [ast.unparse(n) for n in tree.body if isinstance(n, (ast.Import, ast.ImportFrom))]
        offenders = [stmt for stmt in top_level if _is_bypass(ast.parse(stmt).body[0])]
        assert offenders == [], f"{module.__name__} 顶层不得引入旁路实现: {offenders}"

    def _outside_functions(node: ast.AST, in_function: bool = False) -> list[str]:
        inside = in_function or isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        is_import = isinstance(node, (ast.Import, ast.ImportFrom))
        found = [ast.unparse(node)] if is_import and _is_bypass(node) and not inside else []
        for child in ast.iter_child_nodes(node):
            found += _outside_functions(child, inside)
        return found

    hooks_tree = ast.parse(Path(hooks.__file__).read_text(encoding="utf-8"))
    assert _outside_functions(hooks_tree) == [], "旁路导入必须留在钩子方法内部"


# ── 组合器 ───────────────────────────────────────────────────────────


def _recording(name: str, calls: list, *, replay=None):
    """记录每个阶段调用的钩子实现（带载荷的阶段同时记录载荷）。"""
    from nonebot_plugin_parser.matchers import hooks

    class _Recording(hooks.ParseHooks):
        async def on_start(self, ctx):
            calls.append((name, "on_start"))

        async def try_replay(self, ctx):
            calls.append((name, "try_replay"))
            return replay

        async def on_replay_sent(self, ctx):
            calls.append((name, "on_replay_sent"))

        async def abandon_replay(self, ctx):
            calls.append((name, "abandon_replay"))

        async def on_send_error(self, ctx, msg):
            calls.append((name, "on_send_error", msg))

        async def on_success(self, ctx, result):
            calls.append((name, "on_success"))

        async def on_delivered(self, ctx, result, keyword):
            calls.append((name, "on_delivered", keyword))

        async def on_tip(self, ctx, msg, kind):
            calls.append((name, "on_tip", kind))

        async def on_failure(self, ctx, kind, msg):
            calls.append((name, "on_failure", kind))

    return _Recording()


async def test_composite_fans_out_in_order_for_every_phase():
    """每个阶段都按注册顺序调用全部钩子，载荷原样透传。"""
    from nonebot_plugin_parser.matchers import hooks

    calls: list = []
    composite = hooks.CompositeHooks(_recording("a", calls), _recording("b", calls))
    ctx = hooks.ParseContext(url="u", keyword="k", platform="p")

    await composite.on_start(ctx)
    assert await composite.try_replay(ctx) is None
    await composite.on_replay_sent(ctx)
    await composite.abandon_replay(ctx)
    await composite.on_send_error(ctx, "m")
    await composite.on_success(ctx, "r")
    await composite.on_delivered(ctx, "r", "kw")
    await composite.on_tip(ctx, "m", "ignore")
    await composite.on_failure(ctx, "timeout", "m")

    assert [(c[0], c[1]) for c in calls] == [(name, phase) for phase in _PHASES for name in ("a", "b")]
    # 带载荷的阶段逐阶段推进，每个阶段先 a 后 b
    assert [c[2] for c in calls if len(c) == 3] == ["m", "m", "kw", "kw", "ignore", "ignore", "timeout", "timeout"]


async def test_composite_replay_returns_first_hit_and_stops():
    """try_replay：首个返回非 None 的钩子生效，其后的钩子不再探测。"""
    from nonebot_plugin_parser.matchers import hooks

    calls: list = []
    composite = hooks.CompositeHooks(
        _recording("miss", calls), _recording("hit", calls, replay=["msg"]), _recording("never", calls)
    )
    ctx = hooks.ParseContext(url="u", keyword="k", platform="p")

    assert await composite.try_replay(ctx) == ["msg"]
    assert [c[0] for c in calls] == ["miss", "hit"]


def test_chat_row_is_recorded_before_replay():
    """默认钩子集合的顺序：先建聊天行，重放 / 种缓存才能引用它。"""
    from nonebot_plugin_parser.matchers import hooks

    assert [type(h).__name__ for h in hooks.HOOKS._hooks] == ["ChatTaskRecorder", "ResultCacheReplay"]


# ── 跨机缓存钩子的异常口径 ───────────────────────────────────────────


def _ctx(**kwargs):
    from nonebot_plugin_parser.matchers import hooks

    return hooks.ParseContext(url="https://example.com/x", keyword="bili", platform="bilibili", **kwargs)


async def test_replay_hook_passes_context_and_swallows_errors(monkeypatch):
    """探测入参顺序 (url, chat_task_id, profile)；探测本身抛异常 → None（不影响聊天链路）。"""
    from nonebot_plugin_parser.matchers import hooks, rcache_link

    profile = (("qsmusic",), False)
    ctx = _ctx(profile=profile, chat_task_id="t1")
    seen: list = []

    async def _ok(*args):
        seen.append(args)
        return ["msg"]

    monkeypatch.setattr(rcache_link, "try_replay", _ok)
    assert await hooks.ResultCacheReplay().try_replay(ctx) == ["msg"]
    assert seen == [("https://example.com/x", "t1", profile)]

    async def _boom(*args):
        raise RuntimeError("redis down")

    monkeypatch.setattr(rcache_link, "try_replay", _boom)
    assert await hooks.ResultCacheReplay().try_replay(ctx) is None


async def test_abandon_replay_cleans_dir_then_staged(monkeypatch):
    """零发出清场：先删媒体目录再清 staged 清单；没有聊天行时无事可做；清场失败整体吞掉。"""
    from nonebot_plugin_parser.api import media, store
    from nonebot_plugin_parser.matchers import hooks

    calls: list = []

    async def _remove(task_id):
        calls.append(("dir", task_id))

    async def _update(task_id, staged, staged_bytes):
        calls.append(("staged", task_id, staged, staged_bytes))

    monkeypatch.setattr(media, "remove_task_dir", _remove)
    monkeypatch.setattr(store, "update_staged", _update)

    await hooks.ResultCacheReplay().abandon_replay(_ctx(chat_task_id="t1"))
    assert calls == [("dir", "t1"), ("staged", "t1", [], 0)]

    calls.clear()
    await hooks.ResultCacheReplay().abandon_replay(_ctx(chat_task_id=None))
    assert calls == []

    async def _remove_boom(task_id):
        raise OSError("busy")

    monkeypatch.setattr(media, "remove_task_dir", _remove_boom)
    await hooks.ResultCacheReplay().abandon_replay(_ctx(chat_task_id="t2"))  # 不抛即通过


async def test_delivered_hook_seeds_with_final_keyword_and_swallows_errors(monkeypatch):
    """种缓存入参 (result, url, 最终 keyword, chat_task_id, profile)；失败整体吞掉。"""
    from nonebot_plugin_parser.matchers import hooks, rcache_link

    profile = (("qsmusic",), False)
    ctx = _ctx(profile=profile, chat_task_id="t1")
    seen: list = []

    async def _seed(*args):
        seen.append(args)

    monkeypatch.setattr(rcache_link, "seed_from_result", _seed)
    await hooks.ResultCacheReplay().on_delivered(ctx, "result", "live.bili")
    assert seen == [("result", "https://example.com/x", "live.bili", "t1", profile)]

    async def _boom(*args):
        raise RuntimeError("redis down")

    monkeypatch.setattr(rcache_link, "seed_from_result", _boom)
    await hooks.ResultCacheReplay().on_delivered(ctx, "result", "live.bili")  # 不抛即通过


# ── 聊天记录钩子：各阶段写入的终态 ───────────────────────────────────


@pytest.fixture
async def chat_db(tmp_path, monkeypatch):
    from nonebot_plugin_parser.api import chat, store

    monkeypatch.setattr(store, "_DB_PATH", tmp_path / "chat_tasks.db")
    monkeypatch.setattr(chat, "_recording_enabled", True)
    await store.init_db()
    return store


async def test_chat_recorder_on_start_creates_running_row(chat_db):
    from nonebot_plugin_parser.matchers import hooks

    ctx = _ctx()
    await hooks.ChatTaskRecorder().on_start(ctx)

    assert ctx.chat_task_id
    row = await chat_db.get_task(ctx.chat_task_id)
    assert (row["source"], row["status"], row["url"], row["platform"]) == (
        "chat",
        "running",
        "https://example.com/x",
        "bilibili",
    )


@pytest.mark.parametrize(
    ("phase", "args", "status", "error_kind", "error", "cache_hit"),
    [
        ("on_replay_sent", (), "succeeded", None, None, 1),
        ("on_success", ("r",), "succeeded", None, None, 0),
        ("on_send_error", ("发送段 X: boom",), "failed", "send_error", "发送段 X: boom", 0),
        ("on_tip", ("未找到该歌曲", "ignore"), "failed", "ignore", "未找到该歌曲", 0),
        ("on_tip", ("无权限", "tip"), "failed", "tip", "无权限", 0),
        ("on_failure", ("timeout", "解析超时（>90s）"), "failed", "timeout", "解析超时（>90s）", 0),
        ("on_failure", ("parse_error", "ParseException: boom"), "failed", "parse_error", "ParseException: boom", 0),
    ],
)
async def test_chat_recorder_terminal_states(chat_db, phase, args, status, error_kind, error, cache_hit):
    """各阶段写入的 status / error_kind / error / cache_hit 与重构前一致。"""
    from nonebot_plugin_parser.matchers import hooks

    ctx = _ctx()
    recorder = hooks.ChatTaskRecorder()
    await recorder.on_start(ctx)

    await getattr(recorder, phase)(ctx, *args)

    row = await chat_db.get_task(ctx.chat_task_id)
    assert row["status"] == status
    assert row["error_kind"] == error_kind
    assert row["error"] == error
    assert row["cache_hit"] == cache_hit


async def test_chat_recorder_is_noop_without_chat_row(chat_db):
    """没有聊天行（API 关闭时 record_chat_start 返回 None）：各阶段空转、不抛。"""
    from nonebot_plugin_parser.matchers import hooks

    ctx = _ctx(chat_task_id=None)
    recorder = hooks.ChatTaskRecorder()
    await recorder.on_replay_sent(ctx)
    await recorder.on_success(ctx, "r")
    await recorder.on_send_error(ctx, "m")
    await recorder.on_tip(ctx, "m", "tip")
    await recorder.on_failure(ctx, "timeout", "m")

    assert (await chat_db.list_tasks(10, 0)) == (0, [])
