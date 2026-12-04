"""L2：失败链接定时重试。

apscheduler 定时扫描本地失败记录，对每条重新解析：
- 成功 → mark_success（静默删除）
- 语义异常（TipException/IgnoreException：下架/无版权/需登录）→ mark_reported
  终止该记录，不重试（与 parse_retry.py 口径一致）
- 其它失败 → mark_retried；retries 耗尽后交给 L3 上报（见 ``_report_pass``）

重试在定时任务里跑，无用户消息上下文，无法把成功结果回推原用户。
"""

import asyncio
from re import Match

from nonebot import logger

from .config import pconfig
from .parsers import BaseParser
from .exception import TipException, ParseException, IgnoreException
from .failure_store import (
    mark_retried,
    mark_success,
    mark_reported,
    mark_report_failed,
    get_retryable_failures,
    get_unreported_failures,
)
from .failure_reporter import ReportOutcome, report_failure_record

# 单条重试的并发上限，避免一次性重试大量失败链接打爆目标站点
_MAX_CONCURRENT = 3
# 单条重试超时（秒），防止某些 parser 的网络请求挂起
_PER_RETRY_TIMEOUT = 60
# 每轮最多上报条数：服务端限 5 条/分钟/IP，双实例共用出口 IP 时 2×2=4 仍留余量
_MAX_REPORTS_PER_RUN = 2
# 同一条记录累计上报失败到这个次数就放弃（轮询间隔默认 10 分钟 ≈ 2 小时故障容忍）
_MAX_REPORT_ATTEMPTS = 12
# 两条上报之间的间隔（秒），避免自己把自己打进限流
_REPORT_SPACING = 1.0


def _lookup_urls(record: dict) -> list[str]:
    """定位 parser 用的候选链接：上报链接优先，其次记录里的 url。

    聊天链路记下的 url 是正则匹配片段，可能不含域名（``favlist?fid=``、
    ``link/abc``），``search_url`` 的 keyword 子串预检对它必然失败；消息原文里的
    绝对 URL 才能匹配。旧实现遇到这类记录只会一路记「no parser matches」直到
    重试耗尽，真正的错误信息也被覆盖掉。
    """
    url = record.get("url", "")
    report_url = record.get("report_url") or ""
    return [report_url, url] if report_url and report_url != url else [url]


def _locate(record: dict) -> tuple[BaseParser, str, Match[str]] | None:
    """为失败记录找到 parser 并重建 ``(keyword, searched)``；都匹配不上返回 None。"""
    # 经模块内别名调用：公共实现挂在 parsers.registry（与 api 异步任务共用同一函数），
    # 测试 monkeypatch 的也是本模块的这个名字
    for candidate in _lookup_urls(record):
        parser = _find_parser_for_url(candidate)
        if parser is None:
            continue
        try:
            keyword, searched = parser.search_url(candidate)
        except ParseException:
            continue
        return parser, keyword, searched
    return None


async def _retry_one(record: dict) -> None:
    """重试单条失败记录。"""
    url = record.get("url", "")
    if not url:
        return

    located = _locate(record)
    if located is None:
        # 无 parser 能匹配（如平台已禁用），标记重试失败但不反复尝试
        mark_retried(url, "no parser matches this url")
        return
    parser, keyword, searched = located

    try:
        await asyncio.wait_for(parser.parse(keyword, searched), timeout=_PER_RETRY_TIMEOUT)
        # 成功：静默删除
        mark_success(url)
        logger.debug(f"失败链接重试成功，已删除: {url}")
    except (TipException, IgnoreException) as e:
        # Tip/Ignore 是**语义性**结果（作品下架/无版权/需登录/内容不宜等），重试只会
        # 得到同样的答案。旧实现走下面的通用 except 重试 3 轮，把用户本就该看到的
        # 「已下架」一路顶到 failure_retry_max 后当故障上报（可能误报 L3）。
        # 口径与 parse_retry.py 一致：语义异常不重试。这里 mark_reported 终止记录
        # （reported=True 让 get_retryable_failures 不再返回它），但不占 L3 上报配额。
        mark_reported(url)
        logger.debug(f"失败链接重试遇到语义异常, 不再重试: {url} - {type(e).__name__}: {e!s}")
    except Exception as e:
        err = f"{type(e).__name__}: {e!s}"
        # mark_retried 内部对 _failures 的原记录 retries+=1（与本次传入的 record 拷贝解耦）。
        # 上报所需的最新 retries/error 从 _failure 取回，避免手动递增产生双倍计数。
        mark_retried(url, err)
        from . import failure_store

        latest = failure_store.get_failures()
        rec = next((r for r in latest if r.get("url") == url), record)
        # 重试耗尽：上报已启用则保持 reported=False，留给 _report_pass；未启用/未配置
        # 时标记 reported 终止记录，否则每轮扫描都白跑一次
        if int(rec.get("retries", 0)) >= pconfig.failure_retry_max:
            if not _reporting_configured():
                mark_reported(url)
        logger.debug(f"失败链接重试仍失败({rec.get('retries', 0)}/{pconfig.failure_retry_max}): {url} - {err}")


def _reporting_configured() -> bool:
    return bool(pconfig.failure_report_enabled and pconfig.failure_report_url)


async def _report_pass() -> None:
    """L3：上报重试耗尽且尚未上报成功的记录。与重试解耦，每轮重试之后执行。

    旧实现在重试耗尽的当下内联上报一次，不论结果如何都 ``mark_reported``：
    服务端 403/429/重启一律导致记录永久丢失（L3 端到端失效的根因之一）。
    现在 ACCEPTED 即终结；REJECTED 立即终结并留 ERROR 日志；TRANSIENT 记次数，
    下一轮继续，累计到上限才放弃。
    """
    if not _reporting_configured():
        return
    if pconfig.failure_retry_max <= 0:
        # 关闭重试时上报也一并不参与（与改造前一致：max=0 意味着 L2/L3 整体关闭）。
        # 不拦的话每条新失败都会跳过重试直接上报
        return
    pending = get_unreported_failures(pconfig.failure_retry_max)
    for index, rec in enumerate(pending[:_MAX_REPORTS_PER_RUN]):
        url = rec["url"]
        outcome = await report_failure_record(rec)
        if outcome is ReportOutcome.ACCEPTED:
            logger.info(f"失败记录已上报: platform={rec.get('platform')} url={url[:80]}")
        elif outcome is ReportOutcome.REJECTED:
            # 重试不会变好: 终止, 但留下可见的错误日志
            mark_reported(url)
            logger.error(f"失败上报被服务端拒绝, 已放弃: platform={rec.get('platform')} url={url[:80]}")
        elif outcome is ReportOutcome.TRANSIENT:
            attempts = mark_report_failed(url)
            if attempts >= _MAX_REPORT_ATTEMPTS:
                mark_reported(url)
                logger.error(f"失败上报连续 {attempts} 次未成功, 已放弃: url={url[:80]}")
        else:
            # SKIPPED: 上面已校验过配置，走到这里说明配置在两次读取之间变了，下轮再看
            break
        if index < _MAX_REPORTS_PER_RUN - 1:
            await asyncio.sleep(_REPORT_SPACING)


def _find_parser_for_url(url: str) -> BaseParser | None:
    """``find_parser_for_url`` 的模块内别名（公共实现见 parsers.registry.find_parser_for_url）。

    保留独立命名：_retry_one 经本模块的这个别名调用，测试 monkeypatch 的也是它。
    """
    from .parsers.registry import find_parser_for_url

    return find_parser_for_url(url)


async def run_failure_retry() -> None:
    """定时任务入口：扫描并重试所有可重试的失败记录。

    由 apscheduler 在 event loop 中调用。配置关闭时直接返回。
    """
    if not pconfig.failure_retry_enabled:
        return

    max_retries = pconfig.failure_retry_max
    pending = get_retryable_failures(max_retries)
    if pending:
        logger.debug(f"失败链接重试：扫描到 {len(pending)} 条待重试")
        sem = asyncio.Semaphore(_MAX_CONCURRENT)

        async def _bounded(record: dict) -> None:
            async with sem:
                try:
                    await _retry_one(record)
                except Exception as e:
                    # _retry_one 内部已处理业务异常，这里兜底防调度崩
                    logger.warning(f"重试任务异常（不应发生）: {e}")

        await asyncio.gather(*[_bounded(r) for r in pending])

    # 无可重试项时也要走：上一轮因服务端限流/故障没报出去的记录正等着这一轮
    try:
        await _report_pass()
    except Exception:
        logger.exception("失败记录上报轮次异常")
