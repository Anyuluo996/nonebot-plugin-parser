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
    from nonebot import get_bots

    from ..platform_switch import (
        GLOBAL_GROUP_KEY,
        settings_group_keys,
        group_disabled_platforms,
        global_disabled_platforms,
    )
    from ..douyin_slides_switch import legacy_group_keys, is_slides_legacy_group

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

    # bot 离线/已退群但留有定制的群：以 offline 呈现，开关照常可改
    global_disabled = sorted(global_disabled_platforms())
    for key in {*settings_group_keys(), *legacy_group_keys()}:
        if key == GLOBAL_GROUP_KEY or key in live:
            continue
        live[key] = {
            "group_key": key,
            "group_id": key.rsplit("_", 1)[-1],
            "name": None,
            "scope": key.rsplit("_", 1)[0],
            "bots": [],
        }

    groups = []
    for key in sorted(live):
        g = live[key]
        g["online"] = bool(g["bots"])
        g["disabled"] = sorted(group_disabled_platforms(key))
        g["global_disabled"] = global_disabled
        g["slides_legacy"] = is_slides_legacy_group(key)
        groups.append(g)

    return {"bots": bots, "groups": groups}


# ── 用户列表（授权设置的用户选择器数据源） ──────────────────────────

_users_cache_lock = asyncio.Lock()
_users_cache: tuple[float, dict[str, Any]] | None = None


def invalidate_users_cache() -> None:
    """失效用户列表缓存。当前无调用方（授权/群设置写入不影响好友数据），
    作为对称 API 保留，供未来好友数据变更的写入路径配对失效。"""
    global _users_cache
    _users_cache = None


async def _collect_bot_users(bot: Any) -> tuple[list[dict[str, Any]], str | None]:
    """采集单个 bot 的好友/用户列表（OneBot v11 底层 = ``get_friend_list``）。

    容错与 ``_collect_bot`` 同口径：超时/协议端异常转 error 文案返回，
    bot 行保留在响应里（前端可区分「无好友」与「查询失败」）。
    """
    from nonebot_plugin_uninfo import get_interface

    interface = get_interface(bot)
    if interface is None:
        return [], f"适配器 {bot.adapter.get_name()} 不被 uninfo 支持"
    try:
        users = await asyncio.wait_for(interface.get_users(), timeout=_QUERY_TIMEOUT)
    except asyncio.TimeoutError:
        return [], "用户列表查询超时(协议端无响应)"
    except Exception:
        logger.opt(exception=True).debug(f"admin_page: bot {bot.self_id} 用户列表查询失败")
        return [], "用户列表查询失败(协议端异常)"
    out = [
        {"user_id": u.id, "name": u.name or u.nick or "", "bot": bot.self_id}
        for u in users
        if u.id != bot.self_id  # 排除 bot 自己
    ]
    return out, None


async def collect_users() -> dict[str, Any]:
    """实时采集全部在线 bot 可见的用户（好友），供授权设置的用户选择器。

    与群列表同一容错/缓存口径：单 bot 独立超时报错；3s TTL 缓存锁内单飞。
    返回::

        {"bots": [{self_id, adapter, users, error}],
         "users": [{user_id, name, bots: [self_id...]}]  # 按 user_id 去重合并
        }
    """
    global _users_cache
    import time

    async with _users_cache_lock:
        if _users_cache is not None and time.monotonic() - _users_cache[0] < _GROUPS_CACHE_TTL:
            return _users_cache[1]
        from nonebot import get_bots

        bots: list[dict[str, Any]] = []
        merged: dict[str, dict[str, Any]] = {}
        bot_list = list(get_bots().values())
        results = await asyncio.gather(*(_collect_bot_users(b) for b in bot_list), return_exceptions=True)
        for bot, result in zip(bot_list, results):
            if isinstance(result, BaseException):
                logger.opt(exception=result).debug(f"admin_page: bot {bot.self_id} 用户采集异常")
                bots.append(
                    {
                        "self_id": bot.self_id,
                        "adapter": bot.adapter.get_name(),
                        "users": 0,
                        "error": "用户列表查询失败(采集链异常)",
                    }
                )
                continue
            users, error = result
            bots.append(
                {
                    "self_id": bot.self_id,
                    "adapter": bot.adapter.get_name(),
                    "users": len(users),
                    "error": error,
                }
            )
            if error:
                continue
            for u in users:
                entry = merged.setdefault(u["user_id"], {"user_id": u["user_id"], "name": "", "bots": []})
                if u["name"] and not entry["name"]:
                    entry["name"] = u["name"]
                if bot.self_id not in entry["bots"]:
                    entry["bots"].append(bot.self_id)

        result_data = {"bots": bots, "users": sorted(merged.values(), key=lambda x: x["user_id"])}
        _users_cache = (time.monotonic(), result_data)
        return result_data
