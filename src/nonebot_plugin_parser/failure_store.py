"""解析失败链接本地记录 + 重试状态机。

解析硬失败时（ParseException/DownloadException/未预期错误），把链接、平台、
错误原因、时间记录到 data_dir/parse_failures.json，供维护者手动排查。

- 按 URL 去重：同链接重复失败只更新 last_seen + count，不堆叠
- 上限 MAX_FAILURES 条：超过时淘汰 last_seen 最旧的
- L1：record_failure 记录（matchers except 分支调用）
- L2：重试状态机 retries/reported，由 failure_retry 定时 job 驱动
- L3：重试耗尽后由 failure_reporter 上报；暂时性故障记在 report_attempts 上，
  reported 置位代表该记录已终结（上报成功 / 被拒收 / 放弃）
"""

import time
from typing import Any
from pathlib import Path

from nonebot import logger

from .config import pconfig
from .persist import JsonStore

_FAILURES_PATH: Path = pconfig.data_dir / "parse_failures.json"
MAX_FAILURES = 200


def _normalize_failures(data: Any) -> dict[str, dict[str, Any]]:
    if isinstance(data, dict):
        return data
    logger.warning(f"parse_failures.json 结构异常（非 dict），已重置: {type(data)}")
    return {}


# 绑定模块级容器名与路径名：读盘结果写回 _failures，落盘取其当前值（见 JsonStore）
_STORE = JsonStore(
    globals(),
    "_failures",
    "_FAILURES_PATH",
    context="解析失败记录持久化",
    default={},
    normalizer=_normalize_failures,
    serializer=lambda failures: failures,
)


def _load_or_initialize() -> dict[str, dict[str, Any]]:
    """从磁盘加载失败记录；文件不存在或损坏则初始化为空。"""
    return _STORE.load()


# 内存缓存：url -> 失败记录 dict。模块加载时从磁盘恢复。
_failures: dict[str, dict[str, Any]] = _load_or_initialize()


def _save() -> None:
    """把内存缓存刷盘（同步，失败记录频率低；原子写防截断）。"""
    _STORE.save()


def record_failure(url: str, platform: str, error: str, *, report_url: str | None = None) -> None:
    """L1：记录一条解析失败。

    URL 已存在则更新 last_seen + count+1（重置 retries/reported，给重试新机会）；
    不存在则新增，超 MAX_FAILURES 淘汰最旧。
    记录本身失败只 log warning，不抛异常（不阻断主解析流程）。

    ``report_url`` 是 L3 上报用的链接：``url`` 在聊天链路上是正则命中的片段
    （可能是裸 BV 号），上报时优先用消息原文里覆盖它的绝对 URL。未传则上报 ``url``。
    """
    try:
        now = int(time.time())
        if existing := _failures.get(url):
            existing["last_seen"] = now
            existing["count"] = int(existing.get("count", 1)) + 1
            existing["error"] = error  # 更新为最新错误信息
            existing["platform"] = platform
            # 用户重新触发了同一链接 → 重置重试状态，给 L2 新的重试机会
            existing["retries"] = 0
            existing["reported"] = False
            existing["report_attempts"] = 0
            # 旧记录（上报改造前落盘的）缺 report_url，补齐后再按本次传入值更新
            existing.setdefault("report_url", url)
            if report_url:
                existing["report_url"] = report_url
        else:
            _failures[url] = {
                "url": url,
                "platform": platform,
                "error": error,
                "first_seen": now,
                "last_seen": now,
                "count": 1,
                "retries": 0,
                "reported": False,
                "report_url": report_url or url,
                "report_attempts": 0,
            }
            # 超限淘汰 last_seen 最旧的
            if len(_failures) > MAX_FAILURES:
                oldest_url = min(_failures, key=lambda u: _failures[u].get("last_seen", 0))
                _failures.pop(oldest_url, None)
        _save()
    except Exception as e:
        logger.warning(f"记录解析失败到本地失败（不影响主流程）: {e}")


# ── L2/L3 状态机 API ───────────────────────────────────────────────


def get_retryable_failures(max_retries: int) -> list[dict[str, Any]]:
    """L2：返回可重试的失败记录（retries<max 且 reported=False）。

    返回每条记录的**浅拷贝**（``dict(r)``），与内存中的 ``_failures`` 解耦：
    ``failure_retry._retry_one`` 会再次 ``retries++``，而本模块的 ``mark_retried``
    也对 ``_failures`` 中的同一条记录 ``retries++``。若返回引用，二者操作同一对象
    会导致一次失败被计 +2（重试预算被腰斩）。返回拷贝后二者各 +1，互不影响。
    """
    return [
        dict(r) for r in _failures.values() if not r.get("reported", False) and int(r.get("retries", 0)) < max_retries
    ]


def mark_retried(url: str, error: str) -> None:
    """L2：记录一次重试失败。retries++ + 更新 error/last_seen + 刷盘。"""
    rec = _failures.get(url)
    if not rec:
        return
    rec["retries"] = int(rec.get("retries", 0)) + 1
    rec["error"] = error
    rec["last_seen"] = int(time.time())
    _save()


def mark_reported(url: str) -> None:
    """L3：标记已上报。reported=True + 刷盘。

    ``reported=True`` 同时是记录的终态标记：上报成功、服务端确定性拒收、重试耗尽
    但上报未启用，以及 L2 遇到语义异常，都经它让 ``get_retryable_failures`` 不再返回该记录。
    """
    rec = _failures.get(url)
    if not rec:
        return
    rec["reported"] = True
    _save()


def get_unreported_failures(max_retries: int) -> list[dict[str, Any]]:
    """L3：重试已耗尽（retries>=max）且尚未上报成功的记录，按 first_seen 从旧到新。

    与 ``get_retryable_failures`` 一样返回浅拷贝。没耗尽的记录不在此列：
    还没到上报时机。
    """
    pending = [dict(r) for r in _failures.values() if not r.get("reported", False)]
    exhausted = [r for r in pending if int(r.get("retries", 0)) >= max_retries]
    return sorted(exhausted, key=lambda r: r.get("first_seen", 0))


def mark_report_failed(url: str) -> int:
    """L3：一次上报未成功（暂时性故障）。report_attempts++，返回累计次数。"""
    rec = _failures.get(url)
    if not rec:
        return 0
    rec["report_attempts"] = int(rec.get("report_attempts", 0)) + 1
    _save()
    return rec["report_attempts"]


def mark_success(url: str) -> None:
    """L2：重试成功 → 删除记录（静默）。"""
    if _failures.pop(url, None) is not None:
        _save()


def get_failures() -> list[dict[str, Any]]:
    """读取所有失败记录（按 last_seen 倒序，最新的在前）。供命令/排查使用。"""
    return sorted(_failures.values(), key=lambda r: r.get("last_seen", 0), reverse=True)


def clear_failures() -> None:
    """清空所有失败记录。"""
    _failures.clear()
    _save()
