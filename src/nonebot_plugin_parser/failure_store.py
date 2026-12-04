"""解析失败链接本地记录 + 重试状态机。

解析硬失败时（ParseException/DownloadException/未预期错误），把链接、平台、
错误原因、时间记录到 data_dir/parse_failures.json，供 L2 定时重试与排查。

- 按 URL 去重：同链接重复失败只更新 last_seen + count，不堆叠
- 上限 MAX_FAILURES 条：超过时淘汰 last_seen 最旧的
- L1：record_failure 记录（matchers except 分支调用）
- L2：重试状态机 retries/closed，由 failure_retry 定时 job 驱动；retries 达到
  failure_retry_max 即不再重试，closed 置位代表语义性终结（重试只会得到同样答案）
"""

import re
import time
from typing import Any
from pathlib import Path

from nonebot import logger

from .config import pconfig
from .persist import JsonStore

_FAILURES_PATH: Path = pconfig.data_dir / "parse_failures.json"
MAX_FAILURES = 200

_ABS_URL_RE = re.compile(r"https?://[^\s<>\"'，。！？]+")

# 已删除的「失败上报」功能遗留的字段名：终态标记与绝对链接换成中性名字
_LEGACY_FIELDS = {"reported": "closed", "report_url": "source_url"}


def _normalize_failures(data: Any) -> dict[str, dict[str, Any]]:
    if not isinstance(data, dict):
        logger.warning(f"parse_failures.json 结构异常（非 dict），已重置: {type(data)}")
        return {}
    for rec in data.values():
        if isinstance(rec, dict):
            for old, new in _LEGACY_FIELDS.items():
                if old in rec:
                    rec.setdefault(new, rec.pop(old))
            rec.pop("report_attempts", None)
    return data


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


def extract_source_url(searched: re.Match[str]) -> str:
    """消息原文里覆盖命中片段的绝对 URL；取不到（裸 BV 号 / 分享文案）回退命中片段。

    聊天链路记录的 ``url`` 是 handler 正则的 ``group(0)``，多数不含 scheme
    （``b23.tv/abc``）甚至不含域名（``BV1xx…``）。L2 重试要靠完整链接才能定位 parser。
    """
    hit_start, hit_end, hit = searched.start(), searched.end(), searched.group(0)
    for m in _ABS_URL_RE.finditer(searched.string):
        if m.start() <= hit_start and hit_end <= m.end():
            return m.group(0)
    return hit


def record_failure(url: str, platform: str, error: str, *, source_url: str | None = None) -> None:
    """L1：记录一条解析失败。

    URL 已存在则更新 last_seen + count+1（重置 retries/closed，给重试新机会）；
    不存在则新增，超 MAX_FAILURES 淘汰最旧。
    记录本身失败只 log warning，不抛异常（不阻断主解析流程）。

    ``source_url`` 是 L2 重试定位 parser 用的链接：``url`` 在聊天链路上是正则命中的
    片段（可能是裸 BV 号），重试时优先用消息原文里覆盖它的绝对 URL。未传则用 ``url``。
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
            existing["closed"] = False
            # 缺 source_url 的记录先补成 url，再按本次传入值更新
            existing.setdefault("source_url", url)
            if source_url:
                existing["source_url"] = source_url
        else:
            _failures[url] = {
                "url": url,
                "platform": platform,
                "error": error,
                "first_seen": now,
                "last_seen": now,
                "count": 1,
                "retries": 0,
                "closed": False,
                "source_url": source_url or url,
            }
            # 超限淘汰 last_seen 最旧的
            if len(_failures) > MAX_FAILURES:
                oldest_url = min(_failures, key=lambda u: _failures[u].get("last_seen", 0))
                _failures.pop(oldest_url, None)
        _save()
    except Exception as e:
        logger.warning(f"记录解析失败到本地失败（不影响主流程）: {e}")


# ── L2 状态机 API ──────────────────────────────────────────────────


def get_retryable_failures(max_retries: int) -> list[dict[str, Any]]:
    """L2：返回可重试的失败记录（retries<max 且未终结）。

    返回每条记录的**浅拷贝**（``dict(r)``），与内存中的 ``_failures`` 解耦：调用方
    拿到的 retries 只是快照，重试结果一律经 ``mark_retried`` 等函数改 ``_failures``
    里的原记录。早期返回引用时，``_retry_one`` 与 ``mark_retried`` 对同一对象各 +1，
    一次失败被计 +2（重试预算被腰斩）。
    """
    return [
        dict(r) for r in _failures.values() if not r.get("closed", False) and int(r.get("retries", 0)) < max_retries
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


def mark_closed(url: str) -> None:
    """L2：终结记录。closed=True + 刷盘，``get_retryable_failures`` 不再返回它。

    用于语义性结果（作品下架 / 无版权 / 需登录）：重试只会得到同样的答案。
    普通失败靠 retries 达到上限自然停止，不需要它。
    """
    rec = _failures.get(url)
    if not rec:
        return
    rec["closed"] = True
    _save()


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
