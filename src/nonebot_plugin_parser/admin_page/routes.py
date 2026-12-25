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
_BUCKET_HARD_CAP = 2048
"""桶字典硬上限：反代透传/不覆写 XFF 时攻击者可伪造海量 IP 制造海量桶，
超过上限后新来源直接按限流处理（fail-closed），防 O(n) prune 每请求放大。"""
_rate_buckets: dict[str, list[float]] = defaultdict(list)


def _client_ip(request: Any) -> str:
    """客户端标识：request.client.host。FastAPI/uvicorn 默认不信任 X-Forwarded-For，
    直连场景不可伪造；反代场景的钝化/轮换失效属部署约束（README 有部署要求），代码侧
    以桶硬上限兜底。"""
    return request.client.host if request.client else "unknown"


def _prune_bucket(bucket: list[float], now: float) -> list[float]:
    return [t for t in bucket if now - t < _RATE_WINDOW]


def _rate_limited(ip: str) -> bool:
    # 字典尺寸触发的自保护 prune：api 侧有 10 分钟清理 job 兜底，本模块无 job，
    # 成功请求也会留空桶条目，公网/IPv6 扫描换 IP 时须防止无界增长
    if len(_rate_buckets) > 1024:
        prune_rate_buckets()
    if len(_rate_buckets) > _BUCKET_HARD_CAP and ip not in _rate_buckets:
        return True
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

    configured = pconfig.admin_page_token
    if not configured:
        # 未配置 token 时路由本不该注册（startup 已拦）；防未来逻辑改动后
        # compare_digest(b"", b"") 空串匹配直接放行
        raise HTTPException(503, detail="管理页 token 未配置")

    ip = _client_ip(request)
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
    if not hmac.compare_digest(token.encode(), configured.encode()):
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
    from fastapi import Query, Header, Request, Response, APIRouter, HTTPException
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

    class GrantsPayload(BaseModel):
        user_id: str = Field(min_length=1, max_length=64)
        items: list[str] = Field(default_factory=list, description="受控项语义键（空=全部授权）")
        group_key: str | None = Field(default=None, description="null=全局授权，否则群组授权")

    class GrantsRevokePayload(BaseModel):
        user_id: str = Field(min_length=1, max_length=64)
        items: list[str] | None = Field(default=None, description="null=撤销全部授权")
        group_key: str | None = None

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
        ``connect-src 'self'`` 至少断掉注入脚本向**外域**回传的通道（同源重放
        仍需 token 本身，不能据此放松转义纪律）；``frame-ancestors 'none'`` +
        ``X-Frame-Options: DENY`` 阻断点击劫持——页面存有 token 时加载即自动
        连接，可被 iframe 套娃诱导点击。
        """
        csp = (
            "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
            "connect-src 'self'; img-src 'self' data:; form-action 'none'; base-uri 'none'; "
            "frame-ancestors 'none'"
        )
        return HTMLResponse(
            PAGE_HTML,
            headers={"Cache-Control": "no-store", "Content-Security-Policy": csp, "X-Frame-Options": "DENY"},
        )

    async def _read_json_body(request: Any, limit: int = 65536) -> dict[str, Any]:
        """鉴权后的 JSON body 读取：Content-Length 与流式累计双超限检查（413）。

        FastAPI 对声明的 body 参数会在**进入 handler 之前**全量缓冲并解析请求体，
        uvicorn/Starlette 均无默认大小上限——巨包可在鉴权前打满内存/事件循环
        （前置认证 DoS）。故写端点一律只声明 Request，鉴权通过后再走本函数。
        """
        import json as _json

        from fastapi import HTTPException

        declared = request.headers.get("content-length")
        # isascii 先行：非 ASCII 数字（如 "²"）isdigit 为 True 但 int() 抛 ValueError
        if declared is not None and not (declared.isascii() and declared.isdigit()):
            raise HTTPException(400, detail="非法 Content-Length")
        if declared and int(declared) > limit:
            raise HTTPException(413, detail="请求体过大")
        chunks: list[bytes] = []
        total = 0
        async for chunk in request.stream():
            total += len(chunk)
            if total > limit:
                raise HTTPException(413, detail="请求体过大")
            chunks.append(chunk)
        if not chunks:
            raise HTTPException(422, detail="请求体为空")
        try:
            data = _json.loads(b"".join(chunks))
        except ValueError as e:
            raise HTTPException(400, detail=f"请求体不是合法 JSON: {e}") from e
        if not isinstance(data, dict):
            raise HTTPException(422, detail="请求体必须是 JSON 对象")
        return data

    def _parse_payload(model: Any, data: dict[str, Any]) -> Any:
        """JSON dict → pydantic 模型，ValidationError 归一为 422。"""
        from fastapi import HTTPException
        from pydantic import ValidationError

        try:
            return model.model_validate(data)
        except ValidationError as e:
            raise HTTPException(422, detail=str(e)) from e

    @router.get("/api/meta")
    async def get_meta(
        request: Request,
        response: Response,
        authorization: str | None = Header(None),
        x_admin_token: str | None = Header(None, alias="X-Admin-Token"),
    ) -> dict[str, Any]:
        _check_auth(request, authorization, x_admin_token)
        response.headers["Cache-Control"] = "no-store"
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
            "grant_items": sorted(auth.DELEGABLE_ITEMS),
        }

    @router.get("/api/groups")
    async def get_groups(
        request: Request,
        response: Response,
        authorization: str | None = Header(None),
        x_admin_token: str | None = Header(None, alias="X-Admin-Token"),
    ) -> dict[str, Any]:
        _check_auth(request, authorization, x_admin_token)
        response.headers["Cache-Control"] = "no-store"
        return await groups.collect_groups()

    @router.put("/api/groups/{group_key}")
    async def put_group_settings(
        group_key: str,
        request: Request,
        response: Response,
        authorization: str | None = Header(None),
        x_admin_token: str | None = Header(None, alias="X-Admin-Token"),
    ) -> dict[str, Any]:
        _check_auth(request, authorization, x_admin_token)
        response.headers["Cache-Control"] = "no-store"
        _validate_group_key(group_key)
        payload: GroupSettingsPayload = _parse_payload(GroupSettingsPayload, await _read_json_body(request))
        changed: dict[str, Any] = {}
        if payload.disabled is not None:
            changed["disabled"] = set_group_disabled_platforms(group_key, _validate_platforms(payload.disabled))
        if payload.slides_legacy is not None:
            changed["slides_legacy"] = set_slides_legacy_mode_for(group_key, payload.slides_legacy)
        if not changed:
            raise HTTPException(422, detail="请求体不含任何可写设置（null 字段不产生变更）")
        groups.invalidate_cache()
        logger.info(f"admin_page: 群设置变更 group={group_key} {changed} ip={_client_ip(request)}")
        return {"ok": True, "changed": changed}

    @router.put("/api/global")
    async def put_global_platform(
        request: Request,
        response: Response,
        authorization: str | None = Header(None),
        x_admin_token: str | None = Header(None, alias="X-Admin-Token"),
    ) -> dict[str, Any]:
        """全局平台开关（作用于所有群聊，私聊不受限）。"""
        _check_auth(request, authorization, x_admin_token)
        response.headers["Cache-Control"] = "no-store"
        payload: GlobalPlatformPayload = _parse_payload(GlobalPlatformPayload, await _read_json_body(request))
        _validate_platforms([payload.platform])
        changed = set_platform_enabled(GLOBAL_GROUP_KEY, payload.platform, payload.enabled)
        groups.invalidate_cache()
        logger.info(
            f"admin_page: 全局平台开关 platform={payload.platform} enabled={payload.enabled} ip={_client_ip(request)}"
        )
        return {"ok": True, "changed": changed, "global_disabled": sorted(global_disabled_platforms())}

    @router.put("/api/global/all")
    async def put_global_all(
        request: Request,
        response: Response,
        authorization: str | None = Header(None),
        x_admin_token: str | None = Header(None, alias="X-Admin-Token"),
    ) -> dict[str, Any]:
        """整体操作全局定制：enabled=false 全平台关闭，enabled=true 清空定制（恢复全开）。"""
        _check_auth(request, authorization, x_admin_token)
        response.headers["Cache-Control"] = "no-store"
        payload: GlobalAllPayload = _parse_payload(GlobalAllPayload, await _read_json_body(request))
        changed = set_all_platforms_enabled(GLOBAL_GROUP_KEY, payload.enabled)
        groups.invalidate_cache()
        logger.info(f"admin_page: 全局整体操作 enabled={payload.enabled} ip={_client_ip(request)}")
        return {"ok": True, "changed": changed, "global_disabled": sorted(global_disabled_platforms())}

    @router.put("/api/config")
    async def put_config(
        request: Request,
        response: Response,
        authorization: str | None = Header(None),
        x_admin_token: str | None = Header(None, alias="X-Admin-Token"),
    ) -> dict[str, Any]:
        _check_auth(request, authorization, x_admin_token)
        response.headers["Cache-Control"] = "no-store"
        payload = await _read_json_body(request)
        if not payload:
            raise HTTPException(422, detail="请求体为空")
        try:
            saved = overrides_mod.apply_updates(pconfig, payload, overrides_mod.overrides_path(pconfig.data_dir))
        except ValueError as e:
            raise HTTPException(422, detail=str(e)) from e
        logger.info(f"admin_page: 运行时配置已更新: {', '.join(sorted(payload))} ip={_client_ip(request)}")
        return {"ok": True, "overrides": saved}

    @router.delete("/api/config")
    async def delete_config_overrides(
        request: Request,
        response: Response,
        authorization: str | None = Header(None),
        x_admin_token: str | None = Header(None, alias="X-Admin-Token"),
    ) -> dict[str, Any]:
        """移除配置覆盖（回落 .env 值），body: ``{"keys": ["parser_max_size", ...]}``。"""
        _check_auth(request, authorization, x_admin_token)
        response.headers["Cache-Control"] = "no-store"
        payload: OverrideRemovePayload = _parse_payload(OverrideRemovePayload, await _read_json_body(request))
        try:
            saved = overrides_mod.remove_overrides(
                pconfig, payload.keys, overrides_mod.overrides_path(pconfig.data_dir)
            )
        except ValueError as e:
            raise HTTPException(422, detail=str(e)) from e
        logger.info(f"admin_page: 配置覆盖回落 {payload.keys} ip={_client_ip(request)}")
        return {"ok": True, "overrides": saved}

    @router.put("/api/blacklist")
    async def put_blacklist(
        request: Request,
        response: Response,
        authorization: str | None = Header(None),
        x_admin_token: str | None = Header(None, alias="X-Admin-Token"),
    ) -> dict[str, Any]:
        _check_auth(request, authorization, x_admin_token)
        response.headers["Cache-Control"] = "no-store"
        from ..config import gconfig

        payload: BlacklistPayload = _parse_payload(BlacklistPayload, await _read_json_body(request))
        user_id = payload.user_id.strip()
        if not user_id:
            raise HTTPException(422, detail="user_id 不能为空（纯空白）")
        if payload.action == "add":
            if user_id in set(gconfig.superusers):
                raise HTTPException(422, detail="不可拉黑 SUPERUSER")
            changed = auth.add_blacklist(user_id)
        else:
            changed = auth.remove_blacklist(user_id)
        if not changed:
            raise HTTPException(409, detail="状态未变化（已在/不在黑名单）")
        logger.info(f"admin_page: 黑名单 {payload.action} user={user_id} ip={_client_ip(request)}")
        return {"ok": True, "blacklist": auth.get_blacklist()}

    @router.get("/api/users")
    async def get_users(
        request: Request,
        response: Response,
        authorization: str | None = Header(None),
        x_admin_token: str | None = Header(None, alias="X-Admin-Token"),
        group_key: str | None = Query(None),
    ) -> dict[str, Any]:
        """实时群成员列表（授权设置的用户选择器数据源）。

        ``group_key`` 缺省 = 合并全部在线群的成员；指定 = 只取该群（不在线/不存在 422）。
        """
        _check_auth(request, authorization, x_admin_token)
        response.headers["Cache-Control"] = "no-store"
        if group_key is not None:
            _validate_group_key(group_key)
        try:
            return await groups.collect_group_members(group_key)
        except ValueError as e:
            raise HTTPException(422, detail=str(e)) from e

    def _resolve_grant_items(items: list[str]) -> list[str]:
        """受控项归一（语义键/命令名/别名均接受），未识别项 422。"""
        out: list[str] = []
        for raw in items:
            resolved = auth.resolve_item(raw)
            if resolved is None:
                raise HTTPException(422, detail=f"未识别的受控项: {raw}（可用: {', '.join(auth.DELEGABLE_ITEMS)}）")
            if resolved not in out:
                out.append(resolved)
        return out

    def _grant_scope(payload_group_key: str | None) -> str | None:
        if payload_group_key is None:
            return None
        return _validate_group_key(payload_group_key)

    @router.put("/api/grants")
    async def put_grants(
        request: Request,
        response: Response,
        authorization: str | None = Header(None),
        x_admin_token: str | None = Header(None, alias="X-Admin-Token"),
    ) -> dict[str, Any]:
        """授权用户受控项（items 空 = 全部；group_key null = 全局）。"""
        _check_auth(request, authorization, x_admin_token)
        response.headers["Cache-Control"] = "no-store"
        payload: GrantsPayload = _parse_payload(GrantsPayload, await _read_json_body(request))
        user_id = payload.user_id.strip()
        if not user_id:
            raise HTTPException(422, detail="user_id 不能为空（纯空白）")
        items = _resolve_grant_items(payload.items)
        group_key = _grant_scope(payload.group_key)
        if not auth.grant(user_id, items, group_key):
            raise HTTPException(409, detail="授权未变化（已是该配置）")
        scope = "全局" if group_key is None else group_key
        logger.info(f"admin_page: 授权 user={user_id} items={items or '全部'} scope={scope} ip={_client_ip(request)}")
        # 黑名单用户授权可写但判定层不生效（黑名单优先），带标记防管理员困惑
        return {"ok": True, "grants": auth.list_all_grants(), "blacklisted": auth.is_blacklisted(user_id)}

    @router.delete("/api/grants")
    async def delete_grants(
        request: Request,
        response: Response,
        authorization: str | None = Header(None),
        x_admin_token: str | None = Header(None, alias="X-Admin-Token"),
    ) -> dict[str, Any]:
        """撤销授权（items null = 撤销该用户全部；指定列表 = 只移除这些项）。"""
        _check_auth(request, authorization, x_admin_token)
        response.headers["Cache-Control"] = "no-store"
        payload: GrantsRevokePayload = _parse_payload(GrantsRevokePayload, await _read_json_body(request))
        user_id = payload.user_id.strip()
        if not user_id:
            raise HTTPException(422, detail="user_id 不能为空（纯空白）")
        items = None if payload.items is None else _resolve_grant_items(payload.items)
        group_key = _grant_scope(payload.group_key)
        if not auth.revoke(user_id, items, group_key):
            raise HTTPException(409, detail="无可撤销的授权（该用户在此范围没有授权记录）")
        scope = "全局" if group_key is None else group_key
        logger.info(
            f"admin_page: 撤销授权 user={user_id} items={items if items is None else (items or '全部')}"
            f" scope={scope} ip={_client_ip(request)}"
        )
        return {"ok": True, "grants": auth.list_all_grants()}

    @router.delete("/api/groups/{group_key}")
    async def delete_group_settings(
        group_key: str,
        request: Request,
        response: Response,
        authorization: str | None = Header(None),
        x_admin_token: str | None = Header(None, alias="X-Admin-Token"),
    ) -> dict[str, Any]:
        """删除群聊全部定制（平台开关 + 抖音图文模式）：离线残留群从列表消失，
        在线群恢复默认全开。不触碰协议端（不会退群）。"""
        _check_auth(request, authorization, x_admin_token)
        response.headers["Cache-Control"] = "no-store"
        _validate_group_key(group_key)
        changed_disable = set_group_disabled_platforms(group_key, set())
        changed_slides = set_slides_legacy_mode_for(group_key, False)
        if not (changed_disable or changed_slides):
            raise HTTPException(409, detail="该群没有可删除的定制")
        groups.invalidate_cache()
        logger.info(f"admin_page: 删除群定制 group={group_key} ip={_client_ip(request)}")
        return {"ok": True}

    return router
