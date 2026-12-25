"""Web 管理页的 FastAPI 路由。

模块顶层**不 import fastapi**（与 ``api/routes.py`` 同一纪律）：由
:func:`build_router` 在 ``admin_page/__init__.py`` 确认依赖可用后懒导入构建，
未装 extras 时插件导入零影响。

鉴权模型：
- 独立 token（``parser_admin_page_token``），**不与** ``parser_api_token``
  共享——管理页能改所有群的开关与运行时配置，权限面远大于解析 API；
- 静态 HTML 壳不鉴权（不含任何数据），数据端点全部鉴权：``Authorization:
  Bearer <token>`` 或 ``X-Admin-Token: <token>`` 二选一，常量时间比对；
- 鉴权失败按 IP 滑窗限流（与 api 同参数：60s 窗口 10 次失败即 429），
  页面 JS 从 localStorage 带上 token，token 不进 URL。

写端点一律 422/409 显式拒绝非法输入；所有写操作即时生效（热改内存 +
原子落盘），无需重启。
"""

import re
import hmac
import time
from typing import TYPE_CHECKING, Any
from collections import defaultdict

from nonebot import logger

from . import groups
from ..config import pconfig

if TYPE_CHECKING:
    from fastapi import APIRouter

ADMIN_PREFIX = "/parser/admin"

_GROUP_KEY_RE = re.compile(r"^[A-Za-z0-9_.\-:]{1,160}$")
"""群键白名单字符集：``{scope}_{scene_id}``（scope 含 ``_``，scene_id 可含
``-``/``.``）。全局通配键 ``*`` 不在本字符集内，走专用端点。"""

# 鉴权失败按 IP 滑窗限流（参数与 api/routes.py 一致：查桶先于比对 token）
_RATE_LIMIT = 10
_RATE_WINDOW = 60.0
_rate_buckets: dict[str, list[float]] = defaultdict(list)


def _prune_bucket(bucket: list[float], now: float) -> list[float]:
    return [t for t in bucket if now - t < _RATE_WINDOW]


def _rate_limited(ip: str) -> bool:
    # 字典尺寸触发的自保护 prune：api 侧有 10 分钟清理 job 兜底，本模块无 job，
    # 成功请求也会留空桶条目，公网/IPv6 扫描换 IP 时须防止无界增长
    if len(_rate_buckets) > 1024:
        prune_rate_buckets()
    now = time.monotonic()
    bucket = _prune_bucket(_rate_buckets[ip], now)
    _rate_buckets[ip] = bucket
    return len(bucket) >= _RATE_LIMIT


def prune_rate_buckets() -> None:
    """清掉过期桶（供测试复用），防公网扫描把字典撑爆。"""
    now = time.monotonic()
    for ip in list(_rate_buckets.keys()):
        pruned = _prune_bucket(_rate_buckets[ip], now)
        if pruned:
            _rate_buckets[ip] = pruned
        else:
            _rate_buckets.pop(ip, None)


def _check_auth(request: Any, authorization: str | None, admin_token: str | None) -> None:
    """管理页鉴权：token 来自 Bearer 或 X-Admin-Token，常量时间比对。

    比对走 bytes（str 形态遇非 ASCII 输入会 TypeError，绕过限流计数——
    api/routes.py 的实测教训）；token 永不入日志。
    """
    from fastapi import HTTPException

    ip = request.client.host if request.client else "unknown"
    if _rate_limited(ip):
        raise HTTPException(429, detail="too many auth failures", headers={"Retry-After": "60"})
    token = ""
    if authorization and authorization.startswith("Bearer "):
        token = authorization.removeprefix("Bearer ").strip()
    if not token and admin_token:
        token = admin_token.strip()
    if not token:
        _rate_buckets[ip].append(time.monotonic())
        raise HTTPException(401)
    if not hmac.compare_digest(token.encode(), pconfig.admin_page_token.encode()):
        _rate_buckets[ip].append(time.monotonic())
        logger.debug(f"admin_page 鉴权失败 ip={ip} token_len={len(token)}")
        raise HTTPException(403)


def _validate_group_key(group_key: str) -> str:
    from fastapi import HTTPException

    if not _GROUP_KEY_RE.fullmatch(group_key):
        raise HTTPException(422, detail="非法的 group_key")
    return group_key


def _validate_platforms(platforms: list[str]) -> set[str]:
    """平台名白名单校验（PlatformEnum 成员值），返回集合。"""
    from fastapi import HTTPException

    from ..constants import PlatformEnum

    known = {p.value for p in PlatformEnum}
    unknown = [p for p in platforms if p not in known]
    if unknown:
        raise HTTPException(422, detail=f"未知平台: {', '.join(sorted(set(unknown)))}")
    return set(platforms)


def build_router() -> "APIRouter":
    """构建并返回管理页路由（仅在 fastapi 可用时由 admin_page/__init__.py 调用）。"""
    from fastapi import Body, Header, Request, APIRouter, HTTPException
    from pydantic import Field, BaseModel
    from fastapi.responses import HTMLResponse

    from .. import overrides as overrides_mod
    from .page import PAGE_HTML
    from ..matchers import auth
    from ..constants import PlatformEnum
    from ..platform_switch import (
        GLOBAL_GROUP_KEY,
        set_platform_enabled,
        global_disabled_platforms,
        set_all_platforms_enabled,
        set_group_disabled_platforms,
    )
    from ..douyin_slides_switch import set_slides_legacy_mode_for

    router = APIRouter(prefix=ADMIN_PREFIX)

    class GroupSettingsPayload(BaseModel):
        disabled: list[str] | None = Field(default=None, description="群级关闭平台全集（null=不改）")
        slides_legacy: bool | None = Field(default=None, description="抖音图文逐项发送模式（null=不改）")

    class GlobalPlatformPayload(BaseModel):
        platform: str
        enabled: bool

    class GlobalAllPayload(BaseModel):
        enabled: bool

    class BlacklistPayload(BaseModel):
        user_id: str = Field(min_length=1, max_length=64)
        action: str = Field(pattern="^(add|remove)$")

    class OverrideRemovePayload(BaseModel):
        keys: list[str] = Field(min_length=1)

    def _platform_catalog() -> list[dict[str, Any]]:
        """平台目录：value/显示名/是否有解析器实现（显示名取解析器类属性）。"""
        from ..parsers import PARSERS
        from ..parsers.base import BaseParser

        display: dict[str, str] = {}
        for cls in BaseParser.get_all_subclass():
            # Platform.name 声明为 str，运行时是 PlatformEnum 成员——经枚举构造归一
            display[PlatformEnum(cls.platform.name).value] = cls.platform.display_name
        return [
            {"value": p.value, "name": display.get(p.value, p.value), "has_parser": p.value in PARSERS}
            for p in PlatformEnum
        ]

    @router.get("", response_class=HTMLResponse)
    async def admin_page() -> HTMLResponse:
        """管理页静态壳：无数据、不鉴权（token 由页面 JS 持有、随数据端点提交）。

        CSP 是 XSS 的纵深（主修复是前端全量 esc 转义）：页面无任何外部资源，
        ``connect-src 'self'`` 把"注入脚本外传 token"的通道也堵死——即便未来
        出现转义遗漏，脚本也 fetch 不到外域。
        """
        csp = (
            "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
            "connect-src 'self'; img-src 'self' data:; form-action 'none'; base-uri 'none'"
        )
        return HTMLResponse(PAGE_HTML, headers={"Cache-Control": "no-store", "Content-Security-Policy": csp})

    @router.get("/api/meta")
    async def get_meta(
        request: Request,
        authorization: str | None = Header(None),
        x_admin_token: str | None = Header(None, alias="X-Admin-Token"),
    ) -> dict[str, Any]:
        _check_auth(request, authorization, x_admin_token)
        import importlib.metadata

        from nonebot import get_bots

        try:
            version = importlib.metadata.version("nonebot-plugin-parser")
        except importlib.metadata.PackageNotFoundError:
            version = "unknown"
        bots = [{"self_id": bot.self_id, "adapter": bot.adapter.get_name()} for bot in list(get_bots().values())]
        return {
            "version": version,
            "bots": bots,
            "platforms": _platform_catalog(),
            "global_disabled": sorted(global_disabled_platforms()),
            "config": overrides_mod.list_overrides(pconfig),
            "info": {
                "parse_prefix": pconfig.parse_prefix,
                "api_enabled": pconfig.api_enabled,
                "rcache_enabled": pconfig.rcache_enabled,
                "private_always_enabled": True,
            },
            "blacklist": auth.get_blacklist(),
            "grants": auth.list_all_grants(),
        }

    @router.get("/api/groups")
    async def get_groups(
        request: Request,
        authorization: str | None = Header(None),
        x_admin_token: str | None = Header(None, alias="X-Admin-Token"),
    ) -> dict[str, Any]:
        _check_auth(request, authorization, x_admin_token)
        return await groups.collect_groups()

    @router.put("/api/groups/{group_key}")
    async def put_group_settings(
        group_key: str,
        payload: GroupSettingsPayload,
        request: Request,
        authorization: str | None = Header(None),
        x_admin_token: str | None = Header(None, alias="X-Admin-Token"),
    ) -> dict[str, Any]:
        _check_auth(request, authorization, x_admin_token)
        _validate_group_key(group_key)
        changed: dict[str, Any] = {}
        if payload.disabled is not None:
            changed["disabled"] = set_group_disabled_platforms(group_key, _validate_platforms(payload.disabled))
        if payload.slides_legacy is not None:
            changed["slides_legacy"] = set_slides_legacy_mode_for(group_key, payload.slides_legacy)
        if not changed:
            raise HTTPException(422, detail="请求体不含任何可写设置（null 字段不产生变更）")
        return {"ok": True, "changed": changed}

    @router.put("/api/global")
    async def put_global_platform(
        payload: GlobalPlatformPayload,
        request: Request,
        authorization: str | None = Header(None),
        x_admin_token: str | None = Header(None, alias="X-Admin-Token"),
    ) -> dict[str, Any]:
        """全局平台开关（作用于所有群聊，私聊不受限）。"""
        _check_auth(request, authorization, x_admin_token)
        _validate_platforms([payload.platform])
        changed = set_platform_enabled(GLOBAL_GROUP_KEY, payload.platform, payload.enabled)
        return {"ok": True, "changed": changed, "global_disabled": sorted(global_disabled_platforms())}

    @router.put("/api/global/all")
    async def put_global_all(
        payload: GlobalAllPayload,
        request: Request,
        authorization: str | None = Header(None),
        x_admin_token: str | None = Header(None, alias="X-Admin-Token"),
    ) -> dict[str, Any]:
        """整体操作全局定制：enabled=false 全平台关闭，enabled=true 清空定制（恢复全开）。"""
        _check_auth(request, authorization, x_admin_token)
        changed = set_all_platforms_enabled(GLOBAL_GROUP_KEY, payload.enabled)
        return {"ok": True, "changed": changed, "global_disabled": sorted(global_disabled_platforms())}

    @router.put("/api/config")
    async def put_config(
        request: Request,
        payload: dict[str, Any] = Body(...),
        authorization: str | None = Header(None),
        x_admin_token: str | None = Header(None, alias="X-Admin-Token"),
    ) -> dict[str, Any]:
        _check_auth(request, authorization, x_admin_token)
        if not payload:
            raise HTTPException(422, detail="请求体为空")
        try:
            saved = overrides_mod.apply_updates(pconfig, payload, overrides_mod.overrides_path(pconfig.data_dir))
        except ValueError as e:
            raise HTTPException(422, detail=str(e)) from e
        logger.info(f"admin_page: 运行时配置已更新: {', '.join(sorted(payload))}")
        return {"ok": True, "overrides": saved}

    @router.delete("/api/config")
    async def delete_config_overrides(
        payload: OverrideRemovePayload,
        request: Request,
        authorization: str | None = Header(None),
        x_admin_token: str | None = Header(None, alias="X-Admin-Token"),
    ) -> dict[str, Any]:
        """移除配置覆盖（回落 .env 值），body: ``{"keys": ["parser_max_size", ...]}``。"""
        _check_auth(request, authorization, x_admin_token)
        try:
            saved = overrides_mod.remove_overrides(
                pconfig, payload.keys, overrides_mod.overrides_path(pconfig.data_dir)
            )
        except ValueError as e:
            raise HTTPException(422, detail=str(e)) from e
        return {"ok": True, "overrides": saved}

    @router.put("/api/blacklist")
    async def put_blacklist(
        payload: BlacklistPayload,
        request: Request,
        authorization: str | None = Header(None),
        x_admin_token: str | None = Header(None, alias="X-Admin-Token"),
    ) -> dict[str, Any]:
        _check_auth(request, authorization, x_admin_token)
        from ..config import gconfig

        user_id = payload.user_id.strip()
        if payload.action == "add":
            if user_id in set(gconfig.superusers):
                raise HTTPException(422, detail="不可拉黑 SUPERUSER")
            changed = auth.add_blacklist(user_id)
        else:
            changed = auth.remove_blacklist(user_id)
        if not changed:
            raise HTTPException(409, detail="状态未变化（已在/不在黑名单）")
        return {"ok": True, "blacklist": auth.get_blacklist()}

    return router
