"""nonebot-plugin-parser 失败链接接收服务。

单文件 FastAPI 服务，SQLite 存储。仅监听 127.0.0.1，经 nginx 反代对外。

安全模型：
- POST /api/report 公开（无需 key），靠多重校验防滥用：
  · URL 域名白名单：能判定域名的必须来自已知平台；判定不出域名的形态
    （裸 BV 号、``favlist?fid=``、红果分享文案）由 platform 枚举 + 限流兜底
  · platform 必须在已知枚举集合
  · 速率限制（5 次/分钟/IP）
  · 请求体大小上限 + 字段长度上限
  · 服务端去重（同 url_hash 只更新一行）
- GET /api/failures、GET /（HTML）需 Bearer key（防他人读数据）
- key 从环境变量 API_KEY 读，长度校验 ≥32
- 非 root 运行
"""

import os
import re
import hmac
import time
import asyncio
import hashlib
import logging
import sqlite3
from pathlib import Path
from contextlib import suppress, contextmanager, asynccontextmanager
from collections import defaultdict
from urllib.parse import urlparse

from fastapi import Query, Header, FastAPI, Request, HTTPException
from pydantic import Field, BaseModel, field_validator
from fastapi.responses import HTMLResponse, JSONResponse

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
log = logging.getLogger("failure-server")

API_KEY = os.environ.get("API_KEY", "")
DATA_DIR = Path(os.environ.get("DATA_DIR", "/data"))
DB_PATH = DATA_DIR / "failures.db"
RETENTION_DAYS = 90

# 速率限制：每 IP 每分钟最多 N 次 report（公开端点，收紧）
_RATE_LIMIT = 5
_RATE_WINDOW = 60
_rate_buckets: dict[str, list[float]] = defaultdict(list)

MIN_KEY_LEN = 32

# 已知平台域名白名单（POST 上报的 url 能判定出域名时必须命中其一，子域也算）。
# 与插件 handler 正则同步：新增平台的域名要补到这里，否则该平台的上报全部 403 且
# 客户端会放弃该记录。插件仓库的 tests/others/test_failure_report_contract.py 会用
# 每个 handler 的真实样本打一遍本文件，漏域名在 CI 就会暴露。
ALLOWED_DOMAINS: frozenset[str] = frozenset(
    {
        # bilibili（b23.tv / bili2233.cn 为分享短链）
        "bilibili.com",
        "b23.tv",
        "bili2233.cn",
        "biligame.com",
        # douyin（webcast.amemv.com 为直播分享域名）
        "douyin.com",
        "iesdouyin.com",
        "webcast.amemv.com",
        # nga
        "nga.178.com",
        "ngabbs.com",
        "bbs.nga.cn",
        "nga.cn",
        # weibo
        "weibo.com",
        "weibo.cn",
        # xiaohongshu
        "xiaohongshu.com",
        "xhslink.com",
        "xhslink.cn",
        # kuaishou
        "kuaishou.com",
        "chenzhongtech.com",
        # twitter / x
        "twitter.com",
        "x.com",
        # acfun
        "acfun.cn",
        # youtube / tiktok
        "youtube.com",
        "youtu.be",
        "tiktok.com",
        # telegram
        "t.me",
        "telegram.me",
        # zhihu
        "zhihu.com",
        # tieba
        "tieba.baidu.com",
        # 小黑盒
        "xiaoheihe.cn",
        # QQ 音乐（i.y.qq.com / c6.y.qq.com 等均为其子域）
        "y.qq.com",
        # 酷安（coolapk1s.com 为分享短链）
        "coolapk.com",
        "coolapk1s.com",
        # hongguo（红果短剧）: App 分享短链/H5 中间页在 novelquickapp.com，
        # applink.novelquickapp.com 是深链子域，网页版为 hongguoduanju.com。
        # 缺这三个域名时红果失败上报 100% 403，客户端 mark_reported 后永久丢弃。
        "novelquickapp.com",
        "applink.novelquickapp.com",
        "hongguoduanju.com",
        # 其他平台
        "lofter.com",
        "hupu.com",
        "heybox.com",
        "buff.163.com",
        "duitang.com",
        # 网易云（163cn.tv 为分享短链）
        "music.163.com",
        "163cn.tv",
        "kugou.com",
        "pixiv.net",
        "pixivision.net",
    }
)

# 已知 platform 值（POST 上报的 platform 必须命中其一）
ALLOWED_PLATFORMS: frozenset[str] = frozenset(
    {
        "acfun",
        "bilibili",
        "buff",
        "coolapk",
        "douyin",
        "duitang",
        "heybox",
        "hongguo",
        "hupu",
        "illu",
        "kuaishou",
        "kugou",
        "lofter",
        "nga",
        "netease",
        "pixiv",
        "qsmusic",
        "qqmusic",
        "telegram",
        "tieba",
        "tiktok",
        "twitter",
        "weibo",
        "xiaohongshu",
        "youtube",
        "zhihu",
    }
)

# 请求体大小上限（字节）。report 载荷各字段上限合计 < 7 KB，16 KB 已留足 JSON
# 冗余；超限直接 413，不再让 pydantic 白白解析超大请求。不读 body、只看
# Content-Length：chunked（无该 header）的极端请求由反代层 client_max_body_size 兜底。
_MAX_BODY_BYTES = 16 * 1024


async def _enforce_body_size_limit(request: Request, call_next):
    """独立小中间件：Content-Length 超限直接 413。"""
    content_length = request.headers.get("content-length")
    if content_length and content_length.isdigit() and int(content_length) > _MAX_BODY_BYTES:
        return JSONResponse(status_code=413, content={"detail": "request body too large"})
    return await call_next(request)


# 持引用防 GC：asyncio 只保留 create_task 返回值的弱引用，悬空任务可能被中途回收
_maintenance_task: "asyncio.Task[None] | None" = None


@asynccontextmanager
async def _lifespan(_: FastAPI):
    """启动检查 + 保留清理 + 维护循环；关闭时回收后台任务。

    引用的几个函数定义在本文件更下方，调用发生在 lifespan 进入时，名字届时已绑定。
    """
    _startup_checks()
    _run_retention_cleanup()
    global _maintenance_task
    _maintenance_task = asyncio.create_task(_maintenance_loop())
    try:
        yield
    finally:
        task, _maintenance_task = _maintenance_task, None
        if task is not None:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task


app = FastAPI(
    title="parser-failure-server",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    lifespan=_lifespan,
)
app.middleware("http")(_enforce_body_size_limit)


# ── 启动检查（由 _lifespan 在应用启动时调用） ─────────────────────


def _startup_checks():
    if len(API_KEY) < MIN_KEY_LEN:
        raise RuntimeError(f"API_KEY 未设或长度 < {MIN_KEY_LEN}，拒绝启动")
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    _init_db()


# ── 鉴权（仅 GET 端点用） ────────────────────────────────────────


def _check_auth(authorization: str | None = Header(None)) -> None:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401)
    token = authorization.removeprefix("Bearer ").strip()
    # 常量时间比较防时序攻击（stdlib hmac.compare_digest，不手写 —— 自实现的
    # 长度短路也会泄露密钥长度信息）
    if not token or not hmac.compare_digest(token.encode(), API_KEY.encode()):
        raise HTTPException(403)


# ── 速率限制 ─────────────────────────────────────────────────────


def _check_rate(client_ip: str) -> None:
    now = time.time()
    bucket = _rate_buckets[client_ip]
    # 清理过期
    _rate_buckets[client_ip] = [t for t in bucket if now - t < _RATE_WINDOW]
    if len(_rate_buckets[client_ip]) >= _RATE_LIMIT:
        raise HTTPException(429)
    _rate_buckets[client_ip].append(now)


def _prune_rate_buckets() -> None:
    """清掉全过期的限流桶：公开端点 + IPv6 轮换会让每 IP 一桶的字典只增不减。"""
    now = time.time()
    for ip in list(_rate_buckets.keys()):
        pruned = [t for t in _rate_buckets[ip] if now - t < _RATE_WINDOW]
        if pruned:
            _rate_buckets[ip] = pruned
        else:
            _rate_buckets.pop(ip, None)


_HOSTNAME_RE = re.compile(r"^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
_IPV4_RE = re.compile(r"^\d{1,3}(?:\.\d{1,3}){3}$")
# 形似域名、实为文件名的结尾（``playsong.html?songmid=`` 这类匹配片段），不是 TLD
_NOT_TLD = frozenset({"html", "htm", "php", "jsp", "asp", "aspx", "json", "xml", "txt", "csv"})


def _is_hostname(host: str) -> bool:
    """形如域名才算：标签为字母数字加连字符、TLD 至少两个字母；纯数字首段（``123.html``）不算。"""
    if not host or not _HOSTNAME_RE.match(host):
        return False
    first, _, last = host.partition(".")
    return not first.isdigit() and last not in _NOT_TLD


def _extract_host(url: str) -> str | None:
    """上报 url 的域名（小写）。

    客户端上报的 url 不一定是完整链接：handler 正则的匹配片段可能不带 scheme
    （``b23.tv/abc``），甚至不含域名（裸 ``BV…``、``favlist?fid=``、红果分享文案）。
    旧实现直接 ``urlparse().hostname``，这几种一律得到空域名并被 403，客户端还把
    记录标成已上报，导致上报端到端失效。

    返回 None 表示判定不出域名，调用方按 platform 枚举放行；空串表示带着 scheme
    却给不出合法域名（非法 URL、IP 字面量），调用方拒绝。
    """
    u = url.strip()
    has_scheme = "://" in u
    try:
        if has_scheme:
            host = (urlparse(u).hostname or "").rstrip(".").lower()
        else:
            host = re.split(r"[/?#]", u, maxsplit=1)[0].strip().lower().rstrip(".")
    except ValueError:
        # urlparse 对非法 IPv6 字面量等抛 ValueError
        return ""
    if _is_hostname(host):
        return host
    if _IPV4_RE.match(host):
        return ""
    return "" if has_scheme else None


def _host_allowed(host: str) -> bool:
    """域名命中白名单（精确或为白名单域名的子域）即放行。"""
    return any(host == d or host.endswith("." + d) for d in ALLOWED_DOMAINS)


# ── SQLite ───────────────────────────────────────────────────────


@contextmanager
def _get_db():
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def _init_db():
    with _get_db() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS failures (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                url_hash TEXT NOT NULL UNIQUE,        -- UNIQUE：同 url 去重
                url TEXT NOT NULL,
                platform TEXT NOT NULL,
                error TEXT NOT NULL,
                count INTEGER DEFAULT 1,
                retries INTEGER DEFAULT 0,
                first_seen INTEGER,
                last_seen INTEGER,
                received_at INTEGER NOT NULL
            )
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_received ON failures(received_at DESC)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_url_hash ON failures(url_hash)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_platform ON failures(platform)")
        # 兼容旧表（无 UNIQUE）：尝试加约束，已存在则忽略
        try:
            conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_url_hash ON failures(url_hash)")
        except sqlite3.OperationalError:
            pass


def _url_hash(url: str) -> str:
    return hashlib.sha256(url.encode()).hexdigest()[:16]


# ── 请求模型（输入校验） ─────────────────────────────────────────


class ReportPayload(BaseModel):
    url: str = Field(..., min_length=1, max_length=2048)
    platform: str = Field(..., min_length=1, max_length=64)
    error: str = Field(..., max_length=4096)
    first_seen: int | None = None
    last_seen: int | None = None
    count: int = Field(default=1, ge=1, le=1000000)
    retries: int = Field(default=0, ge=0, le=1000000)

    @field_validator("platform")
    @classmethod
    def _platform_must_be_known(cls, v: str) -> str:
        if v not in ALLOWED_PLATFORMS:
            raise ValueError(f"unknown platform: {v}")
        return v


# ── 端点 ─────────────────────────────────────────────────────────


@app.post("/api/report")
async def report(payload: ReportPayload, request: Request):
    """公开上报端点（无需 key）。靠白名单/枚举/限流/去重防滥用。"""
    # 1. URL 域名：能判定域名就必须命中白名单；判定不出域名的形态（裸 ID / 分享文案）
    #    已由上面的 platform 校验限定为已知平台。放在限流之前 —— 403 不消耗限流额度
    host = _extract_host(payload.url)
    if host is not None and not _host_allowed(host):
        raise HTTPException(403)
    # 2. 速率限制
    _check_rate(request.client.host if request.client else "unknown")
    now = int(time.time())
    uh = _url_hash(payload.url)
    with _get_db() as conn:
        # 3. 去重：同 url_hash 存在则更新，不存在则插入
        conn.execute(
            """
            INSERT INTO failures
                (url_hash, url, platform, error, count, retries,
                 first_seen, last_seen, received_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(url_hash) DO UPDATE SET
                error=excluded.error,
                platform=excluded.platform,
                count=excluded.count,
                retries=excluded.retries,
                last_seen=excluded.last_seen,
                received_at=excluded.received_at
            """,
            (
                uh,
                payload.url,
                payload.platform,
                payload.error,
                payload.count,
                payload.retries,
                payload.first_seen or now,
                payload.last_seen or now,
                now,
            ),
        )
    # 日志脱敏：只记 hash + platform，不记完整 url
    log.info("[report] platform=%s url_hash=%s", payload.platform, uh)
    return {"status": "ok"}


@app.get("/api/failures")
async def list_failures(
    authorization: str | None = Header(None),
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    platform: str | None = Query(default=None),
):
    _check_auth(authorization)
    with _get_db() as conn:
        if platform:
            rows = conn.execute(
                "SELECT * FROM failures WHERE platform=? ORDER BY received_at DESC LIMIT ? OFFSET ?",
                (platform, limit, offset),
            ).fetchall()
            total = conn.execute("SELECT COUNT(*) FROM failures WHERE platform=?", (platform,)).fetchone()[0]
        else:
            rows = conn.execute(
                "SELECT * FROM failures ORDER BY received_at DESC LIMIT ? OFFSET ?", (limit, offset)
            ).fetchall()
            total = conn.execute("SELECT COUNT(*) FROM failures").fetchone()[0]
    return {
        "total": total,
        "limit": limit,
        "offset": offset,
        "items": [dict(r) for r in rows],
    }


@app.get("/", response_class=HTMLResponse)
async def index(authorization: str | None = Header(None)):
    """简单 HTML 页面展示最近失败（需 key）。"""
    _check_auth(authorization)
    with _get_db() as conn:
        rows = conn.execute(
            "SELECT platform, error, count, retries, received_at FROM failures ORDER BY received_at DESC LIMIT 100"
        ).fetchall()
    rows_html = (
        "\n".join(
            f"<tr><td>{r['platform']}</td><td><pre>{_esc(r['error'])}</pre></td>"
            f"<td>{r['count']}</td><td>{r['retries']}</td>"
            f"<td>{time.strftime('%Y-%m-%d %H:%M', time.localtime(r['received_at']))}</td></tr>"
            for r in rows
        )
        or "<tr><td colspan=5>(空)</td></tr>"
    )
    return f"""<!doctype html><html><head><meta charset=utf-8>
<title>parser failures</title>
<style>body{{font-family:system-ui;margin:2em}} table{{border-collapse:collapse;width:100%}}
td,th{{border:1px solid #ccc;padding:6px;text-align:left}} pre{{white-space:pre-wrap;max-width:600px;overflow:hidden}}
</style></head><body>
<h2>最近失败链接 (共展示 100 条)</h2>
<table><tr><th>平台</th><th>错误</th><th>次数</th><th>重试</th><th>接收时间</th></tr>
{rows_html}
</table></body></html>"""


@app.get("/health")
async def health():
    """健康检查（无需鉴权，仅返回 ok，供 docker healthcheck / 反代探测）。"""
    return {"status": "ok"}


def _esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


# ── 数据保留清理（启动执行一次 + 每小时周期） ─────────────────────
# 90 天保留是数据保护约束不是家务：长驻进程只在启动时清一次会失效，必须周期执行。


def _run_retention_cleanup():
    cutoff = int(time.time()) - RETENTION_DAYS * 86400
    with _get_db() as conn:
        n = conn.execute("DELETE FROM failures WHERE received_at < ?", (cutoff,)).rowcount
        if n:
            log.info("[cleanup] removed %s records older than %s days", n, RETENTION_DAYS)


async def _maintenance_loop():
    """每小时执行一次保留清理 + 限流桶瘦身（公开端点常驻，不靠重启兜底）。"""
    while True:
        await asyncio.sleep(3600)
        try:
            _run_retention_cleanup()
            _prune_rate_buckets()
        except Exception:
            log.exception("[maintenance] periodic cleanup failed")
