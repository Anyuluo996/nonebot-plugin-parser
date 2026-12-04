"""matcher 包入口。

本模块只保留**核心解析调度**与不依赖凭据/点歌/Telegram 登录的基础命令:
- 解析结果缓存 ``_RESULT_CACHE`` 与 ``parser_handler``
- ``bm`` / ``ym`` / ``blogin`` 命令
- ``register_parser_matcher`` (启动时注册 keyword matcher; 实例化与注册表登记
  委托 :func:`parsers.registry.register_parser_instances`)

运行态注册表 ``KEYWORD_PARSER_MAP`` 及访问器 (``get_parser`` / ``get_parser_by_type``
/ ``find_parser_for_url``) 的**定义**已下沉到 :mod:`parsers.registry` 中立模块
(与 ``platform_switch`` 同一理由：api / failure_retry / parsers.base 需要访问注册表
但不应反向依赖触发层)；本模块按原符号 re-export 同一对象，外部导入路径与测试
monkeypatch 点不变。

凭据管理 / 用户授权与黑名单 / Telegram 登录(2FA) / 点歌 等命令已拆到子模块:
- :mod:`matchers.credential`  网易云/QQ音乐登录登出 + 抖音 ttwid/cookie
- :mod:`matchers.admin`       par授权/拉黑等(并导出共享 helper ``_normalize_user_id``)
- :mod:`matchers.tg_login`    tg授权白名单 + tdl 扫码登录(2FA) + pending 清理
- :mod:`matchers.music`       par点歌 搜索/选择

子模块的命令注册(装饰器 / ``_register_*()``)在 import 时即执行, 故本模块末尾
``from . import credential, admin, tg_login, music`` 触发注册。
``music`` 依赖本模块的 ``_send_parse_result`` 与运行态注册表, 用函数级懒导入规避
循环; 故 ``from . import music`` 必须在二者定义之后(均位于文件前部, 满足)。
"""

import re
import asyncio
from copy import deepcopy
from typing import TYPE_CHECKING, Any, cast

from nonebot import logger, get_driver, on_command
from nonebot.params import CommandArg
from nonebot.typing import T_State
from nonebot.matcher import current_event
from nonebot.adapters import Message
from nonebot_plugin_uninfo import Session, UniSession

from . import auth
from .rule import PSR_FORCE_PARSE_KEY, Searched, SearchResult, on_keyword_regex
from ..utils import LimitedSizeDict
from .filter import is_tg_authorized, is_platform_enabled
from ..config import gconfig, pconfig
from ..helper import UniHelper, UniMessage
from ..parsers import ParseResult, BilibiliParser
from ..renders import get_renderer
from ..exception import TipException, IgnoreException
from ..parse_retry import parse_with_retry
from ..failure_store import record_failure
from ..session_profile import session_profile
from ..failure_reporter import extract_report_url

if TYPE_CHECKING:
    # F10 后 parsers 顶层导出的各 XxxParser 类型是 type[BaseParser] | None（导入隔离
    # 的代价），不含平台专有信息。本模块 bm / ym / blogin 需要平台专有属性，这里仅
    # 类型检查期引入真实类，供调用点把已收窄的类 cast 回精确类型（运行时零开销）。
    from ..parsers.youtube import YouTubeParser as _YouTubeParserType
    from ..parsers.bilibili import BilibiliParser as _BilibiliParserType
from ..parsers.registry import (
    KEYWORD_PARSER_MAP as KEYWORD_PARSER_MAP,
)
from ..parsers.registry import (
    get_parser as get_parser,
)
from ..parsers.registry import (
    get_parser_by_type as get_parser_by_type,
)
from ..parsers.registry import (
    find_parser_for_url as find_parser_for_url,
)
from ..parsers.registry import (
    register_parser_instances,
)


@get_driver().on_startup
def register_parser_matcher():
    """注册 keyword matcher。实例化与注册表登记在 registry.register_parser_instances
    （幂等，含逐平台实例化失败隔离），本钩子只负责"建 matcher"。
    """
    enabled_classes = register_parser_instances()

    patterns = [p for _cls in enabled_classes for p in _cls._key_patterns]
    matcher = on_keyword_regex(*patterns)
    matcher.append_handler(parser_handler)


# 缓存结果。键 = (命中串, 会话画像)：同一链接在默认群与「关了某平台 / 开了抖音
# 图文逐项发送」的群里产物与策略不同，不得互踩；私聊 / API / 无群级定制的群
# 归一为默认画像 ()，共享同一键（session_profile 模块注释）。
_RESULT_CACHE = LimitedSizeDict[tuple[str, tuple], ParseResult](max_size=50)

# 同链接并发合并（F04）：键与 _RESULT_CACHE 同源 (命中串, 会话画像)，
# 值为领头协程的结算 future —— None 表示结果不可缓存，跟随者转而自行解析。
# 条目在领头结算时摘除，异常路径由 parser_handler 的 finally 兜底，绝不悬挂跟随者。
_INFLIGHT: dict[tuple[str, tuple], "asyncio.Future[ParseResult | None]"] = {}


async def safe_reaction(event: object, emoji: str) -> None:
    """添加消息表情回应；失败仅记 debug（纯装饰，不支持表情的适配器属常态）。

    供本模块与 ``matchers.music`` 等发送流程复用，收敛各处
    ``try: message_reaction(...) except Exception: pass`` 样板。
    ``parser_reaction_enabled=false`` 时整体关闭（纯装饰功能，省一次协议端调用）。
    """
    if not pconfig.reaction_enabled:
        return
    try:
        await UniHelper.message_reaction(event, emoji)  # type: ignore[arg-type]
    except Exception:
        logger.opt(exception=True).debug(f"表情回应失败(适配器可能不支持): {emoji}")


# 合并转发发送失败时，降级为逐条直发的上限条数，避免数百节点刷屏
_MAX_FALLBACK_NODES = 20

# 单节点消息发送失败后的重试等待秒数（权衡说明见 _send_parse_result）
_SEND_RETRY_DELAY = 3.0

# bm / ym 命令里音频被下载层跳过时的用户提示。下载层用 IgnoreException 表示
# 「超过大小上限 / 源文件为空」——渲染层会静默跳过该媒体，但命令场景没有渲染层兜底
_AUDIO_SKIPPED_TIP = "音频超过大小限制或源文件为空，已取消下载"


def _get_cached_result(cache_key: tuple[str, tuple]) -> ParseResult | None:
    result = _RESULT_CACHE.get(cache_key)
    if result is None:
        return None
    if not result.is_cache_valid():
        logger.debug(f"缓存失效，移除结果: {cache_key[0]}")
        _RESULT_CACHE.pop(cache_key, None)
        return None
    # NOTE: deepcopy 在 is_cache_valid 通过后执行, 之间存在 TOCTOU 窗口
    # (并发下另一协程可能修改 result.repost 的延迟任务)。单线程 asyncio 下
    # dict 操作无 await, 实际安全; 若未来在 deepcopy 前插入 await 需重新评估。
    try:
        return deepcopy(result)
    except (TypeError, RecursionError) as e:
        # 缓存项异常（残留 Task 等）时按未命中处理，避免一条坏缓存打死该链接
        logger.warning(f"缓存深拷贝失败, 移除该缓存: {cache_key[0][:80]} - {e!r}")
        _RESULT_CACHE.pop(cache_key, None)
        return None


def _resolved_keyword(result: ParseResult, entry_keyword: str) -> str:
    """结果最终执行的 handler keyword；未经 ``BaseParser.parse()`` 的对象回退入口 keyword。"""
    return getattr(result, "resolved_keyword", None) or entry_keyword


def _cache_result(cache_key: tuple[str, tuple], result: ParseResult, keyword: str | None = None) -> ParseResult | None:
    """写入本地结果缓存，返回实际存入的快照；None 表示未写（短时效 / 运行态 /
    深拷贝失败）。返回值供 F04 领头结算跟随者 future：快照非 None 才放行跟随者。"""
    if keyword is not None and pconfig.skip_result_cache(keyword):
        logger.debug(f"短时效内容，跳过结果缓存: {keyword} {cache_key[0][:80]}")
        return None
    if not result.is_cache_valid():
        logger.debug(f"跳过缓存运行态结果: {cache_key[0]}")
        return None
    try:
        snapshot = deepcopy(result)
    except (TypeError, RecursionError) as e:
        # 兜底：结果里若残留未落库的 Task（is_cache_valid 漏判的路径），deepcopy 会抛
        # TypeError。缓存只是加速手段，不能让它把「已成功发送」翻成「解析失败」。
        logger.warning(f"跳过缓存(深拷贝失败): {cache_key[0][:80]} - {e!r}")
        return None
    _RESULT_CACHE[cache_key] = snapshot
    return snapshot


async def _await_inflight(cache_key: tuple[str, tuple]) -> ParseResult | None:
    """同键已有请求在处理：等它放行，返回其可缓存快照的深拷贝；无在途请求返回 None。

    ``asyncio.shield`` 包住等待：跟随者被取消只断开自己的等待，不影响领头结算
    （不变量 1）。深拷贝保证跟随者之间、与领头缓存条目互不共享 ``ParseResult``
    （不变量 2，渲染器会临时改写 contents/graphics）。
    """
    fut = _INFLIGHT.get(cache_key)
    if fut is None:
        return None
    snapshot = await asyncio.shield(fut)
    if snapshot is None:
        return None
    try:
        return deepcopy(snapshot)
    except (TypeError, RecursionError):
        # 罕见：按未命中处理，跟随者自行解析（与 _get_cached_result 同一兜底姿势）
        return None


def _register_inflight(cache_key: tuple[str, tuple]) -> "asyncio.Future[ParseResult | None]":
    """登记本协程为同键领头。调用前刚以 ``_await_inflight`` 确认无在途请求，
    单线程 asyncio 下两步之间无让点；并发跟随者等完领头后重查时若撞键，
    保守覆盖 —— 结算只摘自己的条目（:func:`_settle_inflight`），最坏退化为
    重复解析（与现状一致），绝不悬挂等待者。"""
    fut: asyncio.Future[ParseResult | None] = asyncio.get_running_loop().create_future()
    _INFLIGHT[cache_key] = fut
    return fut


def _settle_inflight(
    cache_key: tuple[str, tuple], fut: "asyncio.Future[ParseResult | None]", snapshot: ParseResult | None
) -> None:
    """领头结算：放行跟随者并摘除条目。``snapshot`` 为 ``_cache_result`` 的
    返回值，None = 结果不可缓存（短时效 / 下载失败媒体），跟随者转而自行解析
    （不变量 5）。异常 / 取消路径由 parser_handler 的 finally 以 None 兜底调用
    （不变量 1）。"""
    if fut.done():
        return
    if _INFLIGHT.get(cache_key) is fut:
        # 只摘自己登记的条目：撞键覆盖的极端时序下不误摘新领头的
        del _INFLIGHT[cache_key]
    fut.set_result(snapshot)


def clear_result_cache():
    _RESULT_CACHE.clear()


async def _send_message_list(messages: list["UniMessage[Any]"], *, sent_flag: list[bool] | None = None) -> None:
    """逐条发送 UniMessage 列表（含单节点重试与合并转发降级逻辑）。

    ``sent_flag`` 出参：任一节点**成功发出**即置位（含首次成功、单节点重试成功、
    合并转发降级逐条直发的成功；末尾"仅显示前 N 条"提示不计）。结果缓存重放
    路径据此判定「零发出」——此时清场回源解析兜底，而非直接报失败（P1-B）。
    """
    for message in messages:
        try:
            await message.send()
        except Exception as send_err:
            nodes = UniHelper.extract_forward_nodes(message)
            if len(nodes) <= 1:
                # 单节点消息: 协议端存在「假失败」——如 NapCat/NTQQ sendMsg 回调
                # 超时(retcode=1200, EventRet result=0, 消息实际已发出), 短暂等待
                # 后重试一次, 网络抖动等真失败也可被救回; 代价是假失败场景可能
                # 重复发送同一条, 属已接受的权衡 (2026-09-27 线上 排查结论)。
                # 二次仍失败则上抛二次异常, __context__ 自动链上首次异常。
                logger.warning(f"消息发送失败({send_err!r}), {_SEND_RETRY_DELAY:g}s 后重试一次")
                await asyncio.sleep(_SEND_RETRY_DELAY)
                await message.send()
                if sent_flag is not None:
                    sent_flag.append(True)
            else:
                # 合并转发发送失败 (如 NTQQ sendMsg 超时) 时, 降级为逐条直接发送,
                # 提升协议端兼容性; 转发整体重发有整包重复风险, 直接降级不重试。
                # 降级直发上限：避免数百节点刷屏（如 opus 长文图文字段落）
                fallback_nodes = nodes[:_MAX_FALLBACK_NODES]
                logger.warning(
                    f"合并转发发送失败({send_err!r}), 降级为逐条直接发送 {len(fallback_nodes)}/{len(nodes)} 条"
                )
                for node_msg in fallback_nodes:
                    try:
                        await node_msg.send()
                        if sent_flag is not None:
                            sent_flag.append(True)
                    except Exception:
                        logger.warning(f"降级发送单条消息失败, 跳过该条: {send_err!r}")
                if len(nodes) > _MAX_FALLBACK_NODES:
                    try:
                        await UniMessage(
                            f"（合并转发失败，仅显示前 {_MAX_FALLBACK_NODES} 条，共 {len(nodes)} 条）"
                        ).send()
                    except Exception:
                        logger.warning("降级提示发送失败，跳过")
        else:
            if sent_flag is not None:
                sent_flag.append(True)


async def _send_parse_result(result: ParseResult) -> None:
    """渲染并逐条发送 ``ParseResult``（含单节点重试与合并转发降级逻辑）。

    抽自 :func:`parser_handler`,供「点歌选择后复用现有渲染流水线」场景调用
    (见 :mod:`matchers.music`), 避免渲染+发送代码重复。发送机制收敛于
    :func:`_send_message_list`（结果缓存重放路径同款复用）。
    """
    renderer = get_renderer(result.platform.name)
    messages = [message async for message in renderer.render_messages(result)]
    await _send_message_list(messages)


async def parser_handler(
    sr: SearchResult = Searched(),
    session: Session = UniSession(),
    state: T_State = {},
):
    """统一的解析处理器"""
    # 1. 获取对应平台 parser
    parser = get_parser(sr.keyword)

    # 2. 检查是否使用前缀强制触发
    force_parse = state.get(PSR_FORCE_PARSE_KEY, False)
    logger.debug(f"强制解析标记: {force_parse}, state keys: {list(state.keys())}")

    # 3. 检查平台是否在当前群组被禁用（强制解析时跳过此检查）
    platform_enabled = is_platform_enabled(session, parser.platform.name)
    logger.debug(f"平台 {parser.platform.name} 启用状态: {platform_enabled}")

    if not force_parse and not platform_enabled:
        logger.debug(f"平台 {parser.platform.name} 在群组 {session.scene_path} 中已被禁用，跳过解析")
        return

    # 3.05 黑名单: 全局封禁用户不解析(自动解析 + 前缀强制解析都不做)
    _session_user = getattr(session, "user", None)
    user_id = str(_session_user.id) if _session_user else None
    if user_id and auth.is_blacklisted(user_id):
        logger.info(f"用户 {user_id} 在全局黑名单中, 跳过解析")
        return

    # 3.06 前缀强制解析授权: 仅当平台被群管「关闭解析」后, 前缀强制解析才需授权。
    # 平台开着时人人可用前缀(行为零变化); 平台关了, 只有被授权的用户能 par+链接 绕过。
    if force_parse and not platform_enabled:
        if not user_id or not auth.is_force_parse_authorized(user_id, session):
            logger.info(f"用户 {user_id} 无强制解析权限, 平台 {parser.platform.name} 已被关闭")
            raise TipException("该平台已被关闭，你没有强制解析权限，请联系管理员")

    # 3.1 Telegram 解析需额外权限：仅 SUPERUSER 或被授权用户可用
    if parser.platform.name == "telegram":
        is_super = user_id is not None and user_id in set(gconfig.superusers)
        authorized = is_super or (user_id is not None and is_tg_authorized(user_id))
        if not authorized:
            logger.info(f"用户 {user_id} 无 Telegram 解析权限，拒绝")
            raise TipException("无 Telegram 解析权限，请联系 SUPERUSER 执行「tg授权」")

    # 3. 添加"处理中"表情
    event = current_event.get()
    await safe_reaction(event, "resolving")

    # 标记本次解析是否因顶层超时失败（由下方 wait_for 置位），
    # 用于 except 分支区分超时与普通异常——比 isinstance(e, TimeoutError) 更精确，
    # 避免误判 parser 内部自行用 asyncio.timeout 抛出的 TimeoutError。
    # 声明在 try 之外：若 try 早期（如缓存读取）抛异常，except 分支引用它仍安全已绑定。
    timed_out = False
    # 聊天来源任务记录（轻量方案：只记状态+失败原因，不存结果载荷）。缓存命中
    # 不记录（并非一次真实解析）。记录本身整体吞异常，永不影响聊天链路。
    chat_task_id: str | None = None
    # F04 并发合并：本地缓存键与领头 future 同样声明在 try 之外，finally 兜底
    # 结算时两者必已绑定（leader_fut 非 None 的前提是 local_key 已赋值）。
    local_key: tuple[str, tuple] | None = None
    leader_fut: "asyncio.Future[ParseResult | None] | None" = None

    try:
        # 4. 获取缓存结果。键 = (命中串, 会话画像)：抖音图文模式 / 群禁用平台
        # 等会话级设置改变产物与策略，同链接不得跨画像互踩（F03b/c）；画像
        # 归一化后私聊与默认群共享同一键。
        cache_key = sr.searched.group(0)
        profile = session_profile(session)
        local_key = (cache_key, profile)
        # 短时效内容（直播等）不读缓存：重放首帧卡片比回源解析更糟。入口 keyword 命中
        # 即跳过，顺带省掉一次跨机缓存探测；写入侧另按最终 handler keyword 判定
        # （b23 短链可能指向直播，入口 keyword 看不出来）。
        skip_cache = pconfig.skip_result_cache(sr.keyword)
        result = None if skip_cache else _get_cached_result(local_key)

        # 4.2 同链接并发合并（F04，D5 默认开）：本地缓存未命中且非短时效时，
        # 先看是否已有同键请求在解析（画像不同不合并，不变量 3）。跟随者等
        # 领头放行后拿深拷贝快照，按缓存命中路径处理 —— 不建聊天行、不探测
        # 跨机重放；领头以 None 放行（失败 / 不可缓存）时跟随者落到下方原流程。
        coalesce = not skip_cache and pconfig.parse_coalesce
        if result is None and coalesce:
            merged = await _await_inflight(local_key)
            if merged is not None:
                result = merged
                logger.debug(f"并发合并命中: {cache_key[:60]}")

        if result is None:
            if coalesce:
                # 领头登记先于聊天行与跨机重放探测：check-then-register 之间无让点，
                # 探测阶段到达的跟随者也能合并进来；领头若命中重放提前返回，finally
                # 兜底以 None 放行，跟随者自行探测/解析（重放命中本就意味着无需解析）。
                leader_fut = _register_inflight(local_key)
            # 5. 执行解析（parse_with_retry 内含：顶层超时兜底 + 解析层即时重试）
            # 顶层超时兜底防止某 parser 网络请求静默挂起导致主流程无限 await
            # （如 curl_cffi 静默忽略 httpx.Timeout）。超时走 except 分支：打 WARNING
            # 日志 + record_failure + fail 表情，从而可被 L2 后台重试救援。
            # 解析层即时重试防平台偶发失败（抖音改版/风控的 403/空 body），重试
            # 成功直接走正常发送链路；全部失败才报错，且仍进 L2 后台重试兜底。
            # 重试不覆盖超时/Telegram 的口径详见 parse_retry 模块注释。
            # Telegram 豁免：其解析阶段需同步下载媒体，tdl 自身 timeout=600s 兜底。
            # NOTE: 超时取消 parse 不会取消 parser 已 create_task 的惰性下载 task
            # （抖音/B站等视频/图片下载在 render 阶段才 await），它们会变孤儿继续
            # 跑完——不会数据损坏（下载在 tempdir/aiofiles async with 内，取消触发
            # __aexit__ 清理），代价是浪费并发槽与带宽，属可接受的短期取舍。
            # NOTE: 真正挂起的 parser 记进 failure_store 后，L2 重试（_PER_RETRY_TIMEOUT=60s
            # < parse_timeout）大概率同样挂起——L2 是尽力而为，最坏消耗 retry 次数后标记
            # reported，不会无限重试。若未来要让 L2 跳过超时记录，可在 record_failure 加
            # is_timeout 标记。
            from ..api.chat import record_chat_start

            chat_task_id = await record_chat_start(cache_key, parser.platform.name)

            # 4.5 跨机结果缓存命中 → 重放渲染产物直发（跳过解析+渲染，二期）。
            # try_replay 内部全吞异常返回 None，这里再兜一层 import/调用异常，
            # 与 record_chat_* 同一原则：缓存永不影响聊天链路。画像透传拼进键，
            # 非默认画像的群只重放同画像群种的条目（F03c：不绕过群级开关）。
            replay: list[UniMessage[Any]] | None = None
            if not skip_cache:
                try:
                    from .rcache_link import try_replay

                    replay = await try_replay(cache_key, chat_task_id, profile)
                except Exception:
                    logger.opt(exception=True).debug("结果缓存重放探测失败（不影响聊天链路）")
            if replay is not None:
                sent_flag: list[bool] = []
                try:
                    await _send_message_list(replay, sent_flag=sent_flag)
                except Exception as send_err:
                    if sent_flag:
                        # 部分发出后才失败：内容已出，重发会重复 —— 与发送段失败
                        # 同口径收口（record_failure + 行置 failed + fail 表情）
                        send_error_msg = f"发送段 {type(send_err).__name__}: {send_err!s}"
                        logger.error(
                            f"缓存重放发送失败(已部分发出) [{parser.platform.display_name}]: "
                            f"{cache_key[:80]} - {send_err!r}"
                        )
                        record_failure(
                            url=cache_key,
                            platform=parser.platform.name,
                            error=send_error_msg,
                            report_url=extract_report_url(sr.searched),
                        )
                        from ..api.chat import record_chat_result

                        await record_chat_result(chat_task_id, ok=False, error_kind="send_error", error=send_error_msg)
                        await safe_reaction(event, "fail")
                        return
                    # 零发出异常 → 与无异常零发出同一处理（下方清场回源）
                if sent_flag:
                    from ..api.chat import record_chat_result

                    await record_chat_result(chat_task_id, ok=True, cache_hit=True)
                    logger.info(f"聊天命中结果缓存: task={(chat_task_id or '?')[:8]}… url={cache_key[:60]}")
                    await safe_reaction(event, "done")
                    return
                # 零发出（发送异常或合并转发降级全部失败）：清掉已物化的媒体目录
                # 与行上的 staged 清单，回源解析兜底（行保持 running，走正常终态）。
                # replay 非 None 必然源于非 None task_id（try_replay 门控），
                # pyright 无法推断，这里显式收窄。
                logger.warning(f"结果缓存重放零发出，回源解析: url={cache_key[:60]}")
                if chat_task_id is not None:
                    try:
                        from ..api.media import remove_task_dir
                        from ..api.store import update_staged

                        await remove_task_dir(chat_task_id)
                        await update_staged(chat_task_id, [], 0)
                    except Exception:
                        logger.opt(exception=True).debug("重放零发出清场失败（不影响回源）")
            try:
                result = await parse_with_retry(parser, sr.keyword, sr.searched)
            except asyncio.TimeoutError:
                timed_out = True
                raise
        else:
            logger.debug(f"命中缓存: {cache_key[:80]}")

        # 6. 渲染内容消息并发送
        # 发送段(含渲染/媒体处理)失败与解析段分开记录: 协议端 ActionFailed
        # (如 NapCat NTQQ sendMsg 回调假超时 retcode=1200)曾被统一误标为
        # 「解析失败」, 误导排查方向 (2026-09-27 案例)。与原异常路径行为一致:
        # 不缓存结果、不置完成表情、置失败表情; 不再向上冒泡, 由本处收口记录。
        try:
            await _send_parse_result(result)
        except Exception as send_err:
            send_error_msg = f"发送段 {type(send_err).__name__}: {send_err!s}"
            logger.exception(f"发送失败 [{parser.platform.display_name}]: {sr.searched.group(0)[:80]}")
            record_failure(
                url=sr.searched.group(0),
                platform=parser.platform.name,
                error=send_error_msg,
                report_url=extract_report_url(sr.searched),
            )
            from ..api.chat import record_chat_result

            await record_chat_result(chat_task_id, ok=False, error_kind="send_error", error=send_error_msg)
            await safe_reaction(event, "fail")
            return

        # 7. 缓存解析结果（直播等短时效内容按最终 handler keyword 跳过）。
        # 返回的快照用于 F04 领头放行：_cache_result 结算后立即放行跟随者
        # （不变量 4），不等聊天记录置成功与种缓存（二者可达数百毫秒）。
        snapshot = _cache_result(local_key, result, keyword=_resolved_keyword(result, sr.keyword))
        if leader_fut is not None and local_key is not None:
            _settle_inflight(local_key, leader_fut, snapshot)

        # 8. 聊天任务置成功 + 添加"完成"表情
        from ..api.chat import record_chat_result

        await record_chat_result(chat_task_id, ok=True)
        await safe_reaction(event, "done")

        # 9. 种跨机结果缓存（二期写路径）。刻意放在完成反馈**之后**（P2-3）：
        # build_result 的长图重切片 + 压缩 + Redis IO 可达数百毫秒，不能挡住
        # 用户完成表情。整体吞异常（缓存永不影响聊天链路）。画像透传拼进键。
        try:
            from .rcache_link import seed_from_result

            await seed_from_result(result, cache_key, _resolved_keyword(result, sr.keyword), chat_task_id, profile)
        except Exception:
            logger.opt(exception=True).debug("种结果缓存失败（不影响聊天链路）")

    except TipException as e:
        # 可恢复的用户提示：发消息，不冒泡成 ERROR
        from ..api.chat import record_chat_result

        await record_chat_result(chat_task_id, ok=False, error_kind="tip", error=e.message)
        try:
            await UniMessage(e.message).send()
        except Exception:
            logger.exception("发送 TipException 提示失败")
        await safe_reaction(event, "done")
    except IgnoreException as e:
        # 语义性结果（歌曲不存在 / R18 未开启 / 平台未配置 / 时长超限）：解析器把给用户
        # 看的文案放在异常里，与 TipException 同待遇 —— 发消息 + done 表情。不记
        # failure_store（重试无意义），不冒泡成 ERROR。此前它落进下面的通用 except：
        # 用户只收到 ❌，还被当成故障进了 L2 重试队列。
        from ..api.chat import record_chat_result

        await record_chat_result(chat_task_id, ok=False, error_kind="ignore", error=e.message)
        try:
            await UniMessage(e.message).send()
        except Exception:
            logger.exception("发送 IgnoreException 提示失败")
        await safe_reaction(event, "done")
    except Exception as e:
        # 解析失败：记录到日志层（原仅存 failure_store，日志层完全不可见）
        if timed_out:
            # 超时用 WARNING + 无堆栈（wait_for 取消的堆栈无排查价值），文案可读
            error_msg = f"解析超时（>{pconfig.parse_timeout}s）"
            logger.warning(
                f"解析超时 [{parser.platform.display_name}]: {sr.searched.group(0)[:80]} (>{pconfig.parse_timeout}s)"
            )
        else:
            # 普通异常用 ERROR + 完整堆栈
            error_msg = f"{type(e).__name__}: {e!s}"
            logger.exception(f"解析失败 [{parser.platform.display_name}]: {sr.searched.group(0)[:80]}")
        # 记录解析失败到本地（供维护者排查，不影响主流程）
        record_failure(
            url=sr.searched.group(0),
            platform=parser.platform.name,
            error=error_msg,
            report_url=extract_report_url(sr.searched),
        )
        # 聊天任务记录失败原因（error 保留异常详情，供维护者按链接排查）
        from ..api.chat import record_chat_result

        await record_chat_result(
            chat_task_id,
            ok=False,
            error_kind="timeout" if timed_out else "parse_error",
            error=error_msg,
        )
        # 发生错误，添加"失败"表情
        await safe_reaction(event, "fail")
        raise
    finally:
        # F04 领头兜底结算（不变量 1）：Tip / Ignore / 解析异常 / 超时 / 取消 /
        # 发送失败提前 return 等任何未经步骤 7 放行的路径，future 一律以 None
        # 结束并摘除条目 —— 跟随者绝不悬挂，转而自行解析。步骤 7 已放行时
        # future 已 done、条目已摘，这里是幂等空转。
        if leader_fut is not None and local_key is not None:
            _settle_inflight(local_key, leader_fut, None)


_BILI_UNAVAILABLE_TIP = "B 站解析器当前不可用（导入失败或平台已被关闭）"


@on_command("bm", priority=3, block=True, rule=auth.not_blacklisted()).handle()
@UniHelper.with_reaction
async def _(message: Message = CommandArg()):
    text = message.extract_plain_text()
    matched = re.search(r"(BV[A-Za-z0-9]{10})(\s\d{1,3})?", text)
    if not matched:
        await UniMessage("请发送正确的 BV 号").finish()

    bvid, page_num = matched.group(1), matched.group(2)
    page_idx = int(page_num) if page_num else 0

    # F10 导入隔离后 BilibiliParser 可能为 None（模块导入失败）；先收窄类型，
    # 平台被关闭（无运行态实例）的情形仍由 get_parser_by_type 的 ValueError 表达
    bili_cls = BilibiliParser
    if bili_cls is None:
        await UniMessage(_BILI_UNAVAILABLE_TIP).finish()
    bili_cls = cast("type[_BilibiliParserType]", bili_cls)
    try:
        parser = get_parser_by_type(bili_cls)
    except ValueError:
        await UniMessage(_BILI_UNAVAILABLE_TIP).finish()

    _, _, audio_url, audio_backups = await parser.extract_download_urls(bvid=bvid, page_index=page_idx)
    if not audio_url:
        await UniMessage("未找到可下载的音频").finish()

    try:
        audio_path = await parser.downloader.download_audio(
            audio_url,
            audio_name=f"{bvid}-{page_idx}.mp3",
            ext_headers=parser.headers,
            backup_urls=audio_backups,
        )
    except IgnoreException:
        await UniMessage(_AUDIO_SKIPPED_TIP).send()
        return
    await UniMessage(await UniHelper.record_seg(audio_path)).send()

    if pconfig.need_upload:
        await UniMessage(await UniHelper.file_seg(audio_path)).send()


from ..download import YTDLP_DOWNLOADER

if YTDLP_DOWNLOADER is not None:
    from ..parsers import YouTubeParser

    @on_command("ym", priority=3, block=True, rule=auth.not_blacklisted()).handle()
    @UniHelper.with_reaction
    async def _(message: Message = CommandArg()):
        text = message.extract_plain_text()
        # F10 导入隔离后 YouTubeParser 可能为 None（模块导入失败）；先收窄类型
        yt_cls = YouTubeParser
        if yt_cls is None:
            await UniMessage("油管解析器当前不可用（导入失败或平台已被关闭）").finish()
        yt_cls = cast("type[_YouTubeParserType]", yt_cls)
        try:
            parser = get_parser_by_type(yt_cls)
        except ValueError:
            await UniMessage("油管解析器当前不可用（导入失败或平台已被关闭）").finish()
        # search_url 不匹配时是抛 ParseException 而非返回 None（原 if not matched
        # 是死分支，垃圾输入直接以未捕获异常冒出，用户无提示）
        from ..parsers.base import ParseException

        try:
            _, matched = parser.search_url(text)
        except ParseException:
            await UniMessage("请发送正确的油管链接").finish()

        url = matched.group(0)

        try:
            audio_path = await YTDLP_DOWNLOADER.download_audio(url)
        except IgnoreException:
            await UniMessage(_AUDIO_SKIPPED_TIP).send()
            return
        await UniMessage(await UniHelper.record_seg(audio_path)).send()

        if pconfig.need_upload:
            await UniMessage(await UniHelper.file_seg(audio_path)).send()


@on_command("blogin", block=True, permission=auth.private_authorized(auth.BILI_LOGIN)).handle()
async def _():
    # 同 bm：先收窄 None（导入失败），平台被关闭仍由 ValueError 表达
    bili_cls = BilibiliParser
    if bili_cls is None:
        await UniMessage(_BILI_UNAVAILABLE_TIP + "，无法扫码登录").finish()
    bili_cls = cast("type[_BilibiliParserType]", bili_cls)
    try:
        parser = get_parser_by_type(bili_cls)
    except ValueError:
        await UniMessage(_BILI_UNAVAILABLE_TIP + "，无法扫码登录").finish()
    qrcode = await parser.login_with_qrcode()
    await UniMessage(await UniHelper.img_seg(qrcode)).send()
    async for msg in parser.check_qr_state():
        await UniMessage(msg).send()


# ── 触发子模块命令注册 ──────────────────────────────────────────────
# credential / admin / tg_login 不依赖本模块内部符号, 可任意顺序导入;
# music 通过函数级懒导入取用 _send_parse_result 与运行态注册表(已在上文定义),
# 故此处 import 安全。每个子模块在自身 import 时执行 _register_*() / 装饰器注册命令。
from . import admin, music, tg_login, credential  # noqa: F401

# ── 向后兼容 re-export ──────────────────────────────────────────────
# 拆分前 _normalize_user_id / _tg_login / _tg_password / _tg_2fa_pending 定义在
# 本模块, 现迁移到 admin / tg_login 子模块。测试与潜在外部代码仍从
# ``nonebot_plugin_parser.matchers`` 顶层导入, 这里重新导出避免破坏。
from .admin import _normalize_user_id  # noqa: F401
from .tg_login import _tg_login, _tg_password, _tg_2fa_pending  # noqa: F401
