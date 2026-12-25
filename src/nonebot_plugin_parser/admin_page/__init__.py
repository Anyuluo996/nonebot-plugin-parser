"""Web 管理页包入口：HTTP 面注册（与 ``api/`` 同一降级哲学）。

启用条件（全部满足才注册路由，缺任一仅 log 不报错，零影响现有链路）：
1. ``parser_admin_page_enabled=True``
2. ``parser_admin_page_token`` 已配置（独立于 api token，见 routes.py 鉴权模型）
3. 已安装 fastapi（extras: ``api``）且 driver 为 FastAPI（有 ``server_app``）

故障隔离与 api 一致：注册链任何一环失败只降级管理页自身，**绝不允许异常
冒出 startup hook 炸掉整个 bot**。管理页不依赖 ``parser_api_enabled``——
两者的启用、鉴权、生命周期完全独立。
"""

from nonebot import logger, get_driver

from ..config import pconfig


@get_driver().on_startup
async def _startup() -> None:
    if not pconfig.admin_page_enabled:
        return
    if not pconfig.admin_page_token:
        logger.warning("parser_admin_page_enabled=True 但未配置 parser_admin_page_token，管理页不注册")
        return

    from ..utils import is_module_available

    if not is_module_available("fastapi"):
        logger.warning("Web 管理页需要 fastapi（uv add nonebot-plugin-parser[api]），未安装，不注册")
        return

    server_app = getattr(get_driver(), "server_app", None)
    if server_app is None:
        logger.warning("当前 driver 非 FastAPI（无 server_app），Web 管理页不注册")
        return

    try:
        from .routes import ADMIN_PREFIX, build_router

        server_app.include_router(build_router())
    except Exception:
        logger.exception("Web 管理页注册失败，本次启动不提供管理页（其余功能不受影响）")
        return
    logger.info(f"Web 管理页已注册: {ADMIN_PREFIX}（请经内网/Tailscale 访问，勿直接暴露公网）")
