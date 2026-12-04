"""``parser_handler`` 的旁路观察者（F13）。

主流程（取结果 → 发送 → 记账）与旁路功能分离：聊天来源任务记录（``api.chat``）与
跨机结果缓存（重放探测 / 零发出清场 / 种缓存）各自实现同一个协议，由
:class:`CompositeHooks` 按注册顺序逐个调用，``parser_handler`` 只依赖抽象
（:data:`HOOKS`）。每加一个旁路功能只需新增一个实现，不必再改最热的那段主流程。

异常口径与重构前各调用点逐一对应，**组合器不做统一兜底**：

- ``api.chat`` 的记录函数自身吞异常（「记录永不影响聊天链路」），钩子照原样直调；
- 重放探测、零发出清场、种缓存三处原本各自 try/except + debug 日志，原样搬进方法；
- ``record_failure``（failure_store）不属于旁路，仍由主流程直接调用。

``api`` 包只在方法内部懒导入：``__init__.py`` 末尾才 ``import api``（其 startup
钩子依赖 DB 初始化、注册顺序敏感），本模块顶层不得引入。
"""

from typing import TYPE_CHECKING, Any, Protocol
from dataclasses import dataclass

from nonebot import logger

if TYPE_CHECKING:
    from ..helper import UniMessage
    from ..parsers import ParseResult


@dataclass(slots=True)
class ParseContext:
    """一次聊天解析请求中钩子可见的状态。"""

    url: str
    """命中串（``sr.searched.group(0)``）：聊天行与跨机缓存键都用它"""
    keyword: str
    """入口 keyword（``sr.keyword``）"""
    platform: str
    """平台名（``parser.platform.name``）"""
    profile: tuple = ()
    """会话画像（默认画像 ``()``），跨机缓存键的组成部分"""
    chat_task_id: str | None = None
    """聊天任务行 id，由 :class:`ChatTaskRecorder` 在 on_start 写入；重放以它为物化目录"""


class ParseHooks(Protocol):
    """旁路观察者协议：方法名即主流程的阶段。未覆写的阶段默认空操作。"""

    async def on_start(self, ctx: ParseContext) -> None:
        """即将回源解析（缓存未命中），在重放探测之前。"""

    async def try_replay(self, ctx: ParseContext) -> "list[UniMessage[Any]] | None":
        """跨机结果缓存命中则返回可直发的消息列表；未命中 / 不适用返回 None。"""
        return None

    async def on_replay_sent(self, ctx: ParseContext) -> None:
        """重放产物已发出，请求到此结束。"""

    async def abandon_replay(self, ctx: ParseContext) -> None:
        """重放产物零发出：清场，主流程随后回源解析。"""

    async def on_send_error(self, ctx: ParseContext, msg: str) -> None:
        """发送段失败（主流程已记 failure_store）。"""

    async def on_success(self, ctx: ParseContext, result: "ParseResult") -> None:
        """发送成功且本地结果已缓存。"""

    async def on_delivered(self, ctx: ParseContext, result: "ParseResult", keyword: str) -> None:
        """「完成」表情已发：请求对用户而言已结束，可做不急的旁路工作。
        ``keyword`` 是结果最终执行的 handler keyword（短时效判定按它做）。"""

    async def on_tip(self, ctx: ParseContext, msg: str, kind: str) -> None:
        """语义性结果（kind = tip / ignore）：主流程随后发提示并加 done 表情。"""

    async def on_failure(self, ctx: ParseContext, kind: str, msg: str) -> None:
        """解析失败（kind = timeout / parse_error）：主流程已记 failure_store，随后加 fail 表情并上抛。"""


class ChatTaskRecorder(ParseHooks):
    """聊天来源任务记录（``api.chat``）。记录函数自身吞异常，这里不加兜底 ——
    与重构前的调用点一致。"""

    async def on_start(self, ctx: ParseContext) -> None:
        from ..api.chat import record_chat_start

        ctx.chat_task_id = await record_chat_start(ctx.url, ctx.platform)

    async def on_replay_sent(self, ctx: ParseContext) -> None:
        from ..api.chat import record_chat_result

        await record_chat_result(ctx.chat_task_id, ok=True, cache_hit=True)

    async def on_send_error(self, ctx: ParseContext, msg: str) -> None:
        await self._record_failed(ctx, "send_error", msg)

    async def on_success(self, ctx: ParseContext, result: "ParseResult") -> None:
        from ..api.chat import record_chat_result

        await record_chat_result(ctx.chat_task_id, ok=True)

    async def on_tip(self, ctx: ParseContext, msg: str, kind: str) -> None:
        await self._record_failed(ctx, kind, msg)

    async def on_failure(self, ctx: ParseContext, kind: str, msg: str) -> None:
        await self._record_failed(ctx, kind, msg)

    async def _record_failed(self, ctx: ParseContext, kind: str, msg: str) -> None:
        from ..api.chat import record_chat_result

        await record_chat_result(ctx.chat_task_id, ok=False, error_kind=kind, error=msg)


class ResultCacheReplay(ParseHooks):
    """跨机结果缓存的聊天侧两端：重放探测（含零发出清场）与解析成功后种缓存。"""

    async def try_replay(self, ctx: ParseContext) -> "list[UniMessage[Any]] | None":
        # try_replay 内部全吞异常返回 None，这里再兜一层 import / 调用异常：
        # 缓存永不影响聊天链路
        try:
            from .rcache_link import try_replay

            return await try_replay(ctx.url, ctx.chat_task_id, ctx.profile)
        except Exception:
            logger.opt(exception=True).debug("结果缓存重放探测失败（不影响聊天链路）")
            return None

    async def abandon_replay(self, ctx: ParseContext) -> None:
        # 零发出：清掉已物化的媒体目录与行上的 staged 清单。replay 非 None 必然源于
        # 非 None 的 chat_task_id（try_replay 门控），pyright 无法推断，这里显式判空。
        if ctx.chat_task_id is None:
            return
        try:
            from ..api.media import remove_task_dir
            from ..api.store import update_staged

            await remove_task_dir(ctx.chat_task_id)
            await update_staged(ctx.chat_task_id, [], 0)
        except Exception:
            logger.opt(exception=True).debug("重放零发出清场失败（不影响回源）")

    async def on_delivered(self, ctx: ParseContext, result: "ParseResult", keyword: str) -> None:
        try:
            from .rcache_link import seed_from_result

            # 画像透传拼进键：非默认画像的条目只有同画像群能命中
            await seed_from_result(result, ctx.url, keyword, ctx.chat_task_id, ctx.profile)
        except Exception:
            logger.opt(exception=True).debug("种结果缓存失败（不影响聊天链路）")


class CompositeHooks(ParseHooks):
    """按注册顺序逐个调用一组钩子。"""

    def __init__(self, *hooks: ParseHooks) -> None:
        self._hooks = hooks

    async def on_start(self, ctx: ParseContext) -> None:
        for hook in self._hooks:
            await hook.on_start(ctx)

    async def try_replay(self, ctx: ParseContext) -> "list[UniMessage[Any]] | None":
        for hook in self._hooks:
            if (replay := await hook.try_replay(ctx)) is not None:
                return replay
        return None

    async def on_replay_sent(self, ctx: ParseContext) -> None:
        for hook in self._hooks:
            await hook.on_replay_sent(ctx)

    async def abandon_replay(self, ctx: ParseContext) -> None:
        for hook in self._hooks:
            await hook.abandon_replay(ctx)

    async def on_send_error(self, ctx: ParseContext, msg: str) -> None:
        for hook in self._hooks:
            await hook.on_send_error(ctx, msg)

    async def on_success(self, ctx: ParseContext, result: "ParseResult") -> None:
        for hook in self._hooks:
            await hook.on_success(ctx, result)

    async def on_delivered(self, ctx: ParseContext, result: "ParseResult", keyword: str) -> None:
        for hook in self._hooks:
            await hook.on_delivered(ctx, result, keyword)

    async def on_tip(self, ctx: ParseContext, msg: str, kind: str) -> None:
        for hook in self._hooks:
            await hook.on_tip(ctx, msg, kind)

    async def on_failure(self, ctx: ParseContext, kind: str, msg: str) -> None:
        for hook in self._hooks:
            await hook.on_failure(ctx, kind, msg)


HOOKS: ParseHooks = CompositeHooks(ChatTaskRecorder(), ResultCacheReplay())
"""parser_handler 使用的钩子集合。顺序即调用顺序：先记聊天行，重放 / 种缓存才能引用它。"""
