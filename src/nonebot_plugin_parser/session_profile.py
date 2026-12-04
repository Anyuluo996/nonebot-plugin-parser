"""会话画像：影响解析产物与策略的群级设置快照（F03b/c）。

结果缓存的键原先只含 URL，隐含「同一 URL 恒产出同一结果」；实际产物还取决于
会话所在群的设置：

- 抖音图文是否合成幻灯片由**群级开关**决定（``douyin_slides_switch``），
  默认模式与逐项发送模式的产物不同；
- 群管关闭的平台集合影响短链跨 parser 路由的走向（``platform_switch``），
  缓存重放不得绕过开关（如群里关了汽水，抖音短链不能重放汽水内容）。

本模块把这两项收敛为一个可哈希的 tuple 画像，供 ``matchers`` 组装本地缓存键、
经 ``profile_token`` 拼进跨机缓存键。画像变化（管理员改开关）后旧键自然失联，
随 TTL/淘汰过期，无需迁移。

中立模块：只依赖 ``platform_switch`` / ``douyin_slides_switch`` 的只读访问器，
不依赖 matchers / api。画像做**归一化**：私聊、非消息上下文（API / L2 重试等）
与无任何群级定制的群一律返回 ``()`` —— 三者解析行为相同，共享同一份缓存，
且跨机键保持存量格式（默认画像的 token 为空串，见 :func:`profile_token`）。
"""

import hashlib

from nonebot_plugin_uninfo import Session

from .platform_switch import get_group_key, disabled_platforms_for
from .douyin_slides_switch import is_slides_legacy_group


def session_profile(session: Session | None) -> tuple:
    """影响解析产物/策略的群级设置快照；私聊与非消息上下文为空画像 ``()``。

    返回值（归一化后只有两种形态）：
    - ``()``：默认画像（私聊 / 非消息上下文 / 群无任何定制）；
    - ``(已禁用平台有序快照, 是否抖音图文逐项发送)``：有任一群级定制的群。
    """
    if session is None:
        return ()
    if session.scene.is_private:
        return ()
    group_key = get_group_key(session)
    disabled = tuple(sorted(disabled_platforms_for(group_key)))
    slides_legacy = is_slides_legacy_group(group_key)
    if not disabled and not slides_legacy:
        # 归一化：无群级定制的群行为与私聊完全一致，共用默认画像
        return ()
    return (disabled, slides_legacy)


def profile_token(profile: tuple) -> str:
    """跨机缓存键的画像 token：默认画像为空串（存量键格式不变），其余取画像
    ``repr`` 的 sha256 前 8 位 —— 画像不进 Redis 明文，键长度也可控。"""
    if not profile:
        return ""
    return hashlib.sha256(repr(profile).encode()).hexdigest()[:8]
