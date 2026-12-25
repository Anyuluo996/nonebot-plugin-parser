import time
import asyncio

from nonebot import logger, require, get_driver
from nonebot.plugin import PluginMetadata, inherit_supported_adapters

require("nonebot_plugin_alconna")
require("nonebot_plugin_uninfo")

from .utils import safe_unlink
from .config import Config, pconfig
from .download import DOWNLOADER

# matchers 触发层必须经包根导入才会加载（命令注册 / startup hook 都在其 import 时
# 登记）。刻意放在自身依赖(config/download)之后、与原有顺序一致。
from .matchers import clear_result_cache

__plugin_meta__ = PluginMetadata(
    name="链接分享解析 Alconna 版",
    description="支持B站|抖音|红果短剧|微博|小红书|快手|AcFun|YouTube|TikTok|Twitter|Pixiv|Telegram|NGA|知乎|网易云|QQ音乐|酷狗|汽水音乐|虎扑|酷安|LOFTER|堆糖|BUFF|小黑盒|ILLU|贴吧",
    usage=(
        "发送支持平台的(BV号/链接/小程序/卡片)即可\n"
        "其他命令:\n"
        "  bm BV号 <分集> (下载B站音频)\n"
        "  ym 链接 (下载油管音频)\n"
        "  blogin (扫码获取B站凭据)"
    ),
    type="application",
    homepage="https://github.com/fllesser/nonebot-plugin-parser",
    config=Config,
    supported_adapters=inherit_supported_adapters("nonebot_plugin_alconna", "nonebot_plugin_uninfo"),
    extra={
        "author": "fllesser",
        "email": "fllessive@gmail.com",
        "homepage": "https://github.com/fllesser/nonebot-plugin-parser",
    },
)

require("nonebot_plugin_apscheduler")
from nonebot_plugin_apscheduler import scheduler

from .download import is_tdl_available


@get_driver().on_startup
def _check_tdl():
    """启动时检测 tdl 二进制是否可用，不可用则降级（仅 Telegram 解析受影响）。"""
    if is_tdl_available():
        logger.info("tdl 可用，Telegram 解析已就绪")
    else:
        logger.warning(
            "tdl 二进制不可用，Telegram 解析将不可用。"
            "请安装 tdl (https://github.com/iyear/tdl) 并执行 `tdl login`，"
            "或配置 parser_tdl_path 指向 tdl 路径。"
        )


@get_driver().on_startup
def _check_parser_imports():
    """启动时汇总解析器可用性（不阻塞其余平台启动）。

    F10 把解析器改为逐个隔离导入：某个平台模块导入失败不再炸掉整个插件，但导入
    隔离不能掩盖真实的依赖损坏（缺包/装包失败），故这里对 ``_FAILED_PARSERS`` 汇总
    打一条 ERROR；QQ 音乐的缺依赖（模块可导入、外部包缺失）保持原有 WARNING 口径。
    """
    from .parsers import _FAILED_PARSERS, _QQMUSIC_AVAILABLE

    if _FAILED_PARSERS:
        logger.error(f"以下解析器模块导入失败，对应平台已跳过: {_FAILED_PARSERS}")
    if not _QQMUSIC_AVAILABLE:
        logger.warning(
            "qqmusic-api-python 未安装或加载失败，QQ音乐解析将不可用（其余平台正常）。"
            "执行 `pip install qqmusic-api-python` 或 `uv sync` 后重启即可恢复。"
        )


@get_driver().on_shutdown
async def close_downloader():
    await DOWNLOADER.close()


@scheduler.scheduled_job("cron", hour=1, minute=0, id="parser-clean-local-cache")
async def clean_plugin_cache():
    # 先清结果缓存再删文件。顺序反了会有一个窗口：缓存里的 ParseResult 仍引用
    # 已被删除的渲染图/本体，命中的请求拿到 ENOENT。放最前面且不进下面的
    # try —— 它不依赖文件删除结果，是每天一次的兜底清理。
    clear_result_cache()
    try:
        try:
            entries = list(pconfig.cache_dir.iterdir())
        except FileNotFoundError:
            # 首次启动还没下载过任何东西：没什么可清，也不必每天报一次错
            return
        # mtime 宽限：跳过最近 10 分钟内修改的文件 —— 可能是正在写入的 .part
        # 临时文件或正在发送的缓存，误删会让进行中的下载/发送拿到 ENOENT；
        # 这类文件留给下一轮（job 每天 01:00 跑一次）即可
        grace_seconds = 600
        now = time.time()
        files = []
        for f in entries:
            try:
                if f.is_file() and now - f.stat().st_mtime >= grace_seconds:
                    files.append(f)
            except OSError:
                continue  # 文件在列举与 stat 之间被删/被锁，跳过即可
        if not files:
            logger.info("No cache files to clean")
            return

        # 并发删除文件；单个失败（Windows 文件锁等）不中止整轮清理
        results = await asyncio.gather(*(safe_unlink(file) for file in files), return_exceptions=True)
        failed = [f for f, r in zip(files, results) if isinstance(r, BaseException)]
        if failed:
            logger.warning(f"{len(failed)} cache files failed to clean (skip): {[f.name for f in failed]}")
        logger.success(f"Successfully cleaned {len(files) - len(failed)} cache files")
    except Exception:
        logger.exception("Error while cleaning cache files")


@scheduler.scheduled_job("interval", hours=1, id="parser-cache-size-guard")
async def cache_size_guard():
    """cache_dir 容量守卫（每小时）。``parser_cache_max_size_mb=0`` 时直接返回。

    cache_dir 此前只增不减：每天清一次之外没有上限，api_media 反而有 2GB 配额。
    总量超上限时按 mtime 从旧到新淘汰到上限的 90% —— 留 10% 余量，避免正好卡在
    阈值上每小时都淘汰一轮。
    """
    max_bytes = pconfig.cache_max_size_mb * 1024 * 1024
    if max_bytes <= 0:
        return
    try:
        try:
            entries = list(pconfig.cache_dir.iterdir())
        except FileNotFoundError:
            return  # 首次启动还没下载过任何东西
        # 与每日清理同口径：10 分钟宽限期内的文件可能是正在写入的 .part 或正在
        # 发送的缓存，任何情况下都不作为淘汰对象
        grace_seconds = 600
        now = time.time()
        files = []  # (路径, mtime, 大小)
        for f in entries:
            try:
                st = f.stat()
            except OSError:
                continue  # 文件在列举与 stat 之间被删/被锁
            if f.is_file() and now - st.st_mtime >= grace_seconds:
                files.append((f, st.st_mtime, st.st_size))

        total = sum(size for _, _, size in files)
        if total <= max_bytes:
            return
        target = int(max_bytes * 0.9)
        victims = []
        for f, _mtime, size in sorted(files, key=lambda item: item[1]):  # mtime 从旧到新
            if total <= target:
                break
            victims.append(f)
            total -= size
        if not victims:
            return  # 超出的全是宽限期内的文件，留给下一轮

        # 淘汰前先清结果缓存：缓存里的 ParseResult 可能正引用这些文件（与每日清理
        # 同一顺序约束）。被淘汰文件对应的消息会走重新解析
        clear_result_cache()
        results = await asyncio.gather(*(safe_unlink(f) for f in victims), return_exceptions=True)
        failed = [f for f, r in zip(victims, results) if isinstance(r, BaseException)]
        logger.info(
            f"cache_dir exceeds limit {pconfig.cache_max_size_mb}MB, "
            f"evicted {len(victims) - len(failed)}/{len(victims)} oldest files"
        )
        if failed:
            logger.warning(f"{len(failed)} cache files failed to evict (skip): {[f.name for f in failed]}")
    except Exception:
        logger.exception("Error while enforcing cache size limit")


def _setup_failure_retry_job() -> None:
    """注册失败链接定时重试 job（L2）。

    间隔分钟数由 pconfig.failure_retry_interval 决定（默认 10 分钟）。
    配置关闭时不注册。单独函数以便动态读配置。
    """
    if not pconfig.failure_retry_enabled:
        return
    interval = pconfig.failure_retry_interval

    @scheduler.scheduled_job("interval", minutes=interval, id="parser-failure-retry")
    async def _failure_retry_job():
        from .failure_retry import run_failure_retry

        try:
            await run_failure_retry()
        except Exception:
            logger.exception("失败链接重试 job 异常")


_setup_failure_retry_job()


@scheduler.scheduled_job("interval", minutes=5, id="parser-tg-2fa-cleanup")
async def _cleanup_tg_2fa_pending():
    """周期清理 ``_tg_2fa_pending`` 中陈旧的 2FA handle。

    用户触发 2FA 后若不发密码(放弃/掉线/超时), 对应的 ``LoginQrHandle`` 会一直
    持有 pty fd、tdl 子进程、daemon 读线程, 造成资源泄漏。本 job 每 5 分钟扫描一次,
    清理创建超过 10 分钟仍未被消费的 pending handle (调用 tdl._terminate_handle
    kill 进程组 + 关 fd)。正常路径(用户发密码消费)不受影响。
    """
    from .matchers.tg_login import _cleanup_stale_2fa

    try:
        n = _cleanup_stale_2fa(max_age_seconds=600)
        if n > 0:
            logger.info(f"清理 {n} 个陈旧的 Telegram 2FA pending handle")
    except Exception:
        logger.exception("tg 2fa pending 清理 job 异常")


# 异步解析 API(HTTP 提交链接 → 任务ID → 轮询结果)与 Web 管理页(浏览器管理
# 所有群的解析开关/运行时配置, 实时群列表)。
# import 即注册 startup/shutdown 钩子; 未启用/缺 fastapi/非 FastAPI driver 时
# startup 内部静默降级(仅 log), 不影响其余功能。置于末尾: api 的 startup 里的
# stale 标记依赖 DB 初始化, 且 hooks 按注册顺序执行, 保持在 matcher 注册之后。
# 两者启用条件、鉴权、生命周期完全独立, 无依赖关系。
from . import (  # noqa: F401
    api,
    admin_page,
)
