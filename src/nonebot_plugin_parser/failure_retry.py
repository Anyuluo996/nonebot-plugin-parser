"""L2：失败链接定时重试。

apscheduler 定时扫描本地失败记录，对每条重新解析：
- 成功 → mark_success（静默删除）
- 语义异常（TipException/IgnoreException：下架/无版权/需登录）→ mark_closed
  终止该记录，不重试（与 parse_retry.py 口径一致）
- 其它失败 → mark_retried；retries 达到 failure_retry_max 后不再出现在待重试列表

重试在定时任务里跑，无用户消息上下文，无法把成功结果回推原用户。
"""

import asyncio
from re import Match

from nonebot import logger

from .config import pconfig
from .parsers import BaseParser
from .exception import TipException, ParseException, IgnoreException
from .failure_store import mark_closed, mark_retried, mark_success, get_retryable_failures

# 单条重试的并发上限，避免一次性重试大量失败链接打爆目标站点
_MAX_CONCURRENT = 3
# 单条重试超时（秒），防止某些 parser 的网络请求挂起
_PER_RETRY_TIMEOUT = 60


def _lookup_urls(record: dict) -> list[str]:
    """定位 parser 用的候选链接：source_url 优先，其次记录里的 url。

    聊天链路记下的 url 是正则匹配片段，可能不含域名（``favlist?fid=``、
    ``link/abc``），``search_url`` 的 keyword 子串预检对它必然失败；消息原文里的
    绝对 URL 才能匹配。
    """
    url = record.get("url", "")
    source_url = record.get("source_url") or ""
    return [source_url, url] if source_url and source_url != url else [url]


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
        # 得到同样的答案。口径与 parse_retry.py 一致：语义异常不重试，mark_closed 终止记录。
        mark_closed(url)
        logger.debug(f"失败链接重试遇到语义异常, 不再重试: {url} - {type(e).__name__}: {e!s}")
    except Exception as e:
        err = f"{type(e).__name__}: {e!s}"
        # mark_retried 内部对 _failures 的原记录 retries+=1（与本次传入的 record 拷贝解耦），
        # 不在这里手动递增，否则一次失败被计 +2（重试预算被腰斩）。
        mark_retried(url, err)
        retries = int(record.get("retries", 0)) + 1
        logger.debug(f"失败链接重试仍失败({retries}/{pconfig.failure_retry_max}): {url} - {err}")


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

    pending = get_retryable_failures(pconfig.failure_retry_max)
    if not pending:
        return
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
