"""L3：失败链接上报客户端。

把重试耗尽的失败记录 POST 到远程服务器（经 nginx 反代 + HTTPS）。
上报端点公开（无需 key），靠服务端白名单/限流/去重防滥用。
上报本身失败只 log warning，不影响主流程。
"""

import re
from enum import Enum
from typing import Any

import httpx  # noqa: F401  # 上报经 utils.http.new_client 创建客户端；保留本名供测试打桩 httpx.AsyncClient
from nonebot import logger

from .config import pconfig
from .failure_store import mark_reported

_REPORT_TIMEOUT = 10
# 与服务端 ReportPayload 的字段长度上限对齐；超长直接截断，免得整条上报被 422 拒收
_MAX_URL_LEN = 2048
_MAX_ERROR_LEN = 4096

_ABS_URL_RE = re.compile(r"https?://[^\s<>\"'，。！？]+")


def extract_report_url(searched: re.Match[str]) -> str:
    """消息原文里覆盖命中片段的绝对 URL；取不到（裸 BV 号 / 分享文案）回退命中片段。

    聊天链路记录的 ``url`` 是 handler 正则的 ``group(0)``，多数不含 scheme
    （``b23.tv/abc``）甚至不含域名（``BV1xx…``）。上报时尽量换成用户贴的完整
    链接，服务端才能按域名白名单校验。
    """
    hit_start, hit_end, hit = searched.start(), searched.end(), searched.group(0)
    for m in _ABS_URL_RE.finditer(searched.string):
        if m.start() <= hit_start and hit_end <= m.end():
            return m.group(0)
    return hit


class ReportOutcome(Enum):
    """单次上报的结果。调用方（failure_retry）据此决定是否重试。"""

    ACCEPTED = "accepted"  # 服务端已接收，记录已标记 reported
    REJECTED = "rejected"  # 确定性拒收（403/422 等），重试不会变好
    TRANSIENT = "transient"  # 限流/服务端故障/网络异常，下一轮再试
    SKIPPED = "skipped"  # 未启用或未配置


async def report_failure_record(record: dict[str, Any]) -> ReportOutcome:
    """上报单条失败记录到远程服务器。

    旧实现对任何非 200 都只返回 False，调用方随即 ``mark_reported`` —— 服务端
    一次 429 或重启就让这条记录永久丢失。现在把「发不出去」和「被拒收」分开，
    暂时性失败由调用方记次数后重试。
    """
    if not pconfig.failure_report_enabled:
        return ReportOutcome.SKIPPED
    url = pconfig.failure_report_url
    if not url:
        logger.warning("失败上报已启用但 url 未配置，跳过")
        return ReportOutcome.SKIPPED

    report_url = record.get("report_url") or record.get("url") or ""
    payload = {
        "url": report_url[:_MAX_URL_LEN],
        "platform": record.get("platform"),
        "error": (record.get("error") or "")[:_MAX_ERROR_LEN],
        "first_seen": record.get("first_seen"),
        "last_seen": record.get("last_seen"),
        "count": record.get("count", 1),
        "retries": record.get("retries", 0),
    }

    try:
        # 经统一出口创建：不读环境代理（容器全局 http_proxy 不该截走上报流量）、
        # 证书校验跟随 parser_verify_ssl。此前裸调 httpx.AsyncClient 两项都是 httpx 默认值
        from .utils.http import new_client

        async with new_client(timeout=_REPORT_TIMEOUT) as client:
            resp = await client.post(url.rstrip("/") + "/api/report", json=payload)
    except Exception as e:
        logger.warning(f"失败上报异常（不影响主流程）: {e}")
        return ReportOutcome.TRANSIENT

    status = resp.status_code
    if 200 <= status < 300:
        mark_reported(record.get("url", ""))
        return ReportOutcome.ACCEPTED
    if status == 429 or status == 408 or status >= 500:
        logger.warning(f"失败上报 HTTP {status}（暂时性，稍后重试）")
        return ReportOutcome.TRANSIENT
    logger.warning(f"失败上报 HTTP {status}（服务端拒收，不再重试）")
    return ReportOutcome.REJECTED
