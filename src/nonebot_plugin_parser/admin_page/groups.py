"""实时群聊列表采集（Web 管理页 ``GET /api/groups`` 的数据源）。

采集链路：``nonebot.get_bots()`` → ``nonebot_plugin_uninfo.get_interface(bot)``
→ ``interface.get_scenes(SceneType.GROUP)``。选 uninfo 而非直接 ``get_group_list``
的理由：与消息链路取 Session 同源（OneBot v11 底层同样落 ``get_group_list``），
且 scope/scene_id 由同一套 adapter 集成给出——群键
``f"{scope}_{scene.id}"`` 与 :func:`platform_switch.get_group_key` 的
``f"{session.scope}_{session.scene_path}"`` 口径天然一致（群场景的
``scene_path`` 即 ``scene.id``），管理页改的开关在消息链路必然命中。

容错口径：单 bot 查询独立超时/独立报错（协议端慢或挂了不拖垮整页、不连坐
其它 bot）；bot 离线或适配器不支持时，仅在 settings 里留有定制的群仍以
``online=false`` 呈现，改开关照常可用（开关是本地 JSON，不依赖协议端）。
"""

import asyncio
from typing import Any

from nonebot import logger

_QUERY_TIMEOUT = 15.0
"""单 bot 群列表查询超时（秒）。OneBot v11 是一次 ``get_group_list`` 调用，
NapCat 空载毫秒级；留到 15s 是给慢协议端余量，避免页面久转。"""


def _group_key_of(scope: Any, scene_id: str) -> str:
    """与 ``platform_switch.get_group_key`` 同构：``f"{session.scope}_{scene_path}"``。

    scope 保持 uninfo 原始对象（str 枚举成员）直接进 f-string，与 Session.scope
    的字符串化行为逐字节一致，不做 str() 预转换（枚举 ``__str__``/``__format__``
    在不同 Python 版本行为不同，两种路径必须同一写法才能保证一致）。
    """
    return f"{scope}_{scene_id}"


async def _collect_bot(bot: Any, live: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """采集单个 bot 的群列表，合并进 ``live``；返回该 bot 的状态行。"""
    from nonebot_plugin_uninfo import SceneType, get_interface

    entry: dict[str, Any] = {
        "self_id": bot.self_id,
        "adapter": bot.adapter.get_name(),
        "groups": 0,
        "error": None,
    }
    try:
        interface = get_interface(bot)
        if interface is None:
            raise NotImplementedError(f"适配器 {entry['adapter']} 不被 uninfo 支持, 无法查询群列表")
        scope = interface.basic_info()["scope"]
        scenes = await asyncio.wait_for(interface.get_scenes(SceneType.GROUP), timeout=_QUERY_TIMEOUT)
    except NotImplementedError as e:
        entry["error"] = str(e)
        return entry
    except asyncio.TimeoutError:
        entry["error"] = "查询群列表超时(协议端无响应)"
        return entry
    except Exception:
        logger.opt(exception=True).debug(f"admin_page: bot {bot.self_id} 群列表查询失败")
        entry["error"] = "查询群列表失败(协议端异常)"
        return entry

    for scene in scenes:
        if not scene.is_group:
            continue
        key = _group_key_of(scope, scene.id)
        g = live.setdefault(
            key,
            {
                "group_key": key,
                "group_id": scene.id,
                "name": scene.name,
                "scope": str(getattr(scope, "value", scope)),
                "bots": [],
            },
        )
        g["bots"].append(bot.self_id)
        if not g["name"] and scene.name:
            g["name"] = scene.name
    entry["groups"] = sum(1 for s in scenes if s.is_group)  # 与页面群列表同一口径
    return entry


_GROUPS_CACHE_TTL = 3.0
"""群列表进程内缓存 TTL（秒）：页面手动刷新连点时不再每次都打协议端
（get_group_list 放大面），3s 内复用上次结果；设置读取不受缓存影响
（settings 段在缓存命中时也会原样返回，属可接受的展示级陈旧）。"""

_cache_lock = asyncio.Lock()
_cache: tuple[float, dict[str, Any]] | None = None


def invalidate_cache() -> None:
    """设置写入后使群列表缓存失效（避免刷新看到最长 3s 的陈旧开关状态）。"""
    global _cache
    _cache = None


async def collect_groups() -> dict[str, Any]:
    """实时采集全部在线 bot 的群列表，并合并群级设置与离线定制群。

    带 3s 进程内 TTL 缓存（锁内单飞），多管理员/多标签页连点刷新不放大协议端负载。
    注意：TTL 窗口内的调用方拿到的是**同一 dict 对象**（当前唯一调用方 FastAPI
    序列化只读不改）；未来若有服务端调用方要改写返回值，须先深拷贝。

    返回::

        {"bots": [{self_id, adapter, groups, error}],
         "groups": [{group_key, group_id, name, scope, bots, online,
                     disabled: [群级定制关闭平台], global_disabled, slides_legacy}]}
    """
    global _cache
    import time

    async with _cache_lock:
        if _cache is not None and time.monotonic() - _cache[0] < _GROUPS_CACHE_TTL:
            return _cache[1]
        result = await _collect_all()
        _cache = (time.monotonic(), result)
        return result


async def _collect_all() -> dict[str, Any]:
    """聚合在线群的实时列表与群级设置（只含 bot 实际所在的群）。"""
    from nonebot import get_bots

    from ..platform_switch import (
        group_disabled_platforms,
        global_disabled_platforms,
    )
    from ..douyin_slides_switch import is_slides_legacy_group

    live: dict[str, dict[str, Any]] = {}
    bots: list[dict[str, Any]] = []
    bot_list = list(get_bots().values())
    # 各 bot 并发采集：串行最坏 N×15s（多协议端离线时页面久转）；
    # _collect_bot 的合并段是纯同步代码，并发写 live 安全
    results = await asyncio.gather(*(_collect_bot(b, live) for b in bot_list), return_exceptions=True)
    for bot, result in zip(bot_list, results):
        if isinstance(result, BaseException):
            logger.opt(exception=result).debug(f"admin_page: bot {bot.self_id} 采集异常")
            continue
        bots.append(result)

    global_disabled = sorted(global_disabled_platforms())
    groups = []
    for key in sorted(live):
        g = live[key]
        g["online"] = bool(g["bots"])
        g["disabled"] = sorted(group_disabled_platforms(key))
        g["global_disabled"] = global_disabled
        g["slides_legacy"] = is_slides_legacy_group(key)
        groups.append(g)

    # 只呈现 bot 实际所在的在线群（用户要求）。bot 退群后残留的群级设置仍在
    # disabled_platforms.json / douyin_slides_legacy.json 中，但不再产生任何效果
    # （没有消息就没有判定入口），自然休眠。
    return {"bots": bots, "groups": [g for g in groups if g["online"]]}


# ── 群成员列表（授权设置的用户选择器数据源） ────────────────────────

_member_cache_lock = asyncio.Lock()
_member_cache: dict[str, tuple[float, dict[str, Any]]] = {}
"""按 scope（group_key 或 ``<all>``）的 3s TTL 缓存，防连点放大协议端负载。"""


async def _collect_bot_group_members(bot: Any, group_id: str) -> tuple[list[dict[str, Any]], str | None]:
    """采集单个 bot 在单个群的成员列表（OneBot v11 底层 = ``get_group_member_list``）。

    容错与 ``_collect_bot`` 同口径：超时/协议端异常转 error 文案返回。
    """
    from nonebot_plugin_uninfo import SceneType, get_interface

    interface = get_interface(bot)
    if interface is None:
        return [], f"适配器 {bot.adapter.get_name()} 不被 uninfo 支持"
    try:
        members = await asyncio.wait_for(interface.get_members(SceneType.GROUP, group_id), timeout=_QUERY_TIMEOUT)
    except asyncio.TimeoutError:
        return [], "群成员查询超时(协议端无响应)"
    except Exception:
        logger.opt(exception=True).debug(f"admin_page: bot {bot.self_id} 群成员查询失败")
        return [], "群成员查询失败(协议端异常)"
    out = [
        # 群名片优先（管理员视角最有辨识度），回落昵称/用户名；排除 bot 自己
        {"user_id": m.user.id, "name": m.nick or m.user.name or m.user.nick or ""}
        for m in members
        if m.user.id != bot.self_id
    ]
    return out, None


async def collect_group_members(group_key: str | None) -> dict[str, Any]:
    """实时采集在线群的成员，供授权设置的用户选择器。

    ``group_key=None`` 合并**全部在线群**的成员（跨群去重）；指定群键则只取该群
    （群不在线/不存在抛 ``ValueError``，路由层转 422）。群列表复用
    :func:`collect_groups` 的 TTL 缓存（成员查询只对在线群发起）。

    返回::

        {"bots": [{self_id, group, members, error}],   # 每 (bot, 群) 一行
         "users": [{user_id, name, groups: [群名...]}]}  # 按 user_id 跨群去重
        }
    """
    import time

    cache_key = group_key or "<all>"
    async with _member_cache_lock:
        cached = _member_cache.get(cache_key)
        if cached is not None and time.monotonic() - cached[0] < _GROUPS_CACHE_TTL:
            return cached[1]

        from nonebot import get_bots

        groups_data = await collect_groups()
        online = [g for g in groups_data["groups"] if g["online"]]
        if group_key is not None:
            targets = [g for g in online if g["group_key"] == group_key]
            if not targets:
                raise ValueError(f"群不在线或不存在: {group_key}")
        else:
            targets = online

        bots_map = get_bots()
        tasks: list[Any] = []
        meta: list[tuple[Any, dict[str, Any]]] = []
        for g in targets:
            for bot_id in g["bots"]:
                bot = bots_map.get(bot_id)
                if bot is None:
                    continue
                tasks.append(_collect_bot_group_members(bot, g["group_id"]))
                meta.append((bot, g))

        results = await asyncio.gather(*tasks, return_exceptions=True)
        bots_out: list[dict[str, Any]] = []
        merged: dict[str, dict[str, Any]] = {}
        for (bot, g), result in zip(meta, results):
            if isinstance(result, BaseException):
                logger.opt(exception=result).debug(f"admin_page: bot {bot.self_id} 群成员采集异常")
                members, error = [], "群成员查询失败(采集链异常)"
            else:
                members, error = result
            bots_out.append({"self_id": bot.self_id, "group": g["group_key"], "members": len(members), "error": error})
            if error:
                continue
            group_label = g["name"] or g["group_id"]
            for u in members:
                entry = merged.setdefault(u["user_id"], {"user_id": u["user_id"], "name": "", "groups": []})
                if u["name"] and not entry["name"]:
                    entry["name"] = u["name"]
                if group_label not in entry["groups"]:
                    entry["groups"].append(group_label)

        result_data = {"bots": bots_out, "users": sorted(merged.values(), key=lambda x: x["user_id"])}
        _member_cache[cache_key] = (time.monotonic(), result_data)
        return result_data
