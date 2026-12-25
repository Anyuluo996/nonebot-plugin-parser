"""群组级平台开关（关闭解析）的存储与判定。

从 ``matchers/filter.py`` 下沉而来：短链跨 parser 路由（``parsers/base.py`` 的
``parse_with_redirect``）也要复用 ``is_platform_enabled`` 判定，而 parsers 层不应
反向依赖 matchers 层，故把与消息匹配无关的存储 / 判定逻辑放在本中立模块；
``matchers/filter.py`` re-export 这些符号并保留命令处理器等 matcher 职责。
"""

from typing import Any

from nonebot_plugin_uninfo import Session

from .config import pconfig
from .persist import JsonStore, load_json_or
from .constants import PlatformEnum

_DISABLED_PLATFORMS_PATH = pconfig.data_dir / "disabled_platforms.json"
_ALL_PLATFORMS = {platform.value for platform in PlatformEnum}


def _normalize_disabled_platforms(data: Any) -> dict[str, set[str]]:
    if not isinstance(data, dict):
        return {}
    # 单个群的数据损坏(值非 list)时跳过该群, 不让坏数据炸掉插件加载
    return {k: set(v) for k, v in data.items() if isinstance(v, list)}


def _serialize_disabled_platforms(disabled: dict[str, set[str]]) -> dict[str, list[str]]:
    return {k: list(v) for k, v in disabled.items()}


# 绑定模块级容器名与路径名：读盘结果写回 _DISABLED_PLATFORMS_DICT，落盘取其当前值
# （见 JsonStore）
_STORE = JsonStore(
    globals(),
    "_DISABLED_PLATFORMS_DICT",
    "_DISABLED_PLATFORMS_PATH",
    context="平台开关持久化",
    default={},
    normalizer=_normalize_disabled_platforms,
    serializer=_serialize_disabled_platforms,
)


def load_disabled_platforms() -> dict[str, set[str]]:
    """加载关闭解析的配置；文件不存在或损坏时返回空（解析全部开启）。"""
    return _STORE.load()


def save_disabled_platforms() -> None:
    """把内存中的关闭解析配置刷盘（原子写）"""
    _STORE.save()


# 内存中关闭解析的配置，格式: {group_key: set(platform_names)}
_DISABLED_PLATFORMS_DICT: dict[str, set[str]] = load_disabled_platforms()


def get_group_key(session: Session) -> str:
    """获取群组的唯一标识符

    由平台名称和会话场景 ID 组成，例如 `QQClient_123456789`。
    """
    return f"{session.scope}_{session.scene_path}"


GLOBAL_GROUP_KEY = "*"
"""全局通配群键：写入 ``_DISABLED_PLATFORMS_DICT[GLOBAL_GROUP_KEY]`` 的平台
对所有群聊生效（私聊不受限），管理页的全局平台开关落点。普通群 key 由
``{scope}_{scene_path}`` 构成，``*`` 不是合法 scope，不会与之冲突。"""


def global_disabled_platforms() -> set[str]:
    """全局（所有群）关闭解析的平台名集合。"""
    return set(_DISABLED_PLATFORMS_DICT.get(GLOBAL_GROUP_KEY, set()))


def combined_disabled_platforms(group_key: str) -> set[str]:
    """该群实际生效的关闭集合 = 全局通配 ∪ 群级定制。

    供 ``session_profile``（结果缓存画像）与 ``is_platform_enabled`` 判定共用；
    返回副本，调用方可放心遍历。
    """
    return _DISABLED_PLATFORMS_DICT.get(GLOBAL_GROUP_KEY, set()) | _DISABLED_PLATFORMS_DICT.get(group_key, set())


def disabled_platforms_for(group_key: str) -> set[str]:
    """只读访问器：该群关闭解析的平台名集合（含全局通配，返回副本）。

    供 ``session_profile`` 组装会话画像等只读场景；写路径仍走开关命令与管理页。
    """
    return combined_disabled_platforms(group_key)


def group_disabled_platforms(group_key: str) -> set[str]:
    """只读访问器：该群**自身**的定制关闭集合（不含全局通配，返回副本）。

    管理页展示/编辑群级定制用：全局开关单独展示，混在一起会让「编辑本群」
    误存全局状态。
    """
    return set(_DISABLED_PLATFORMS_DICT.get(group_key, set()))


def settings_group_keys() -> list[str]:
    """有群级定制的全部群键（不含全局通配键），升序。"""
    return sorted(k for k in _DISABLED_PLATFORMS_DICT if k != GLOBAL_GROUP_KEY)


def is_platform_enabled(session: Session, platform_name: str) -> bool:
    """判断指定平台在当前会话中是否启用

    Args:
        session: 会话信息
        platform_name: 平台名称

    Returns:
        bool: 平台是否启用
    """
    if session.scene.is_private:
        return True

    return platform_name not in combined_disabled_platforms(get_group_key(session))


def set_platform_enabled(group_key: str, platform_name: str, enabled: bool) -> bool:
    """开关 ``group_key``（可为全局通配键）下某平台的解析，返回是否产生变更。

    ``enabled=True`` 时若该键集合变空则整键移除（与 ``开启解析`` 命令同一
    语义：空集合等价于无定制）；调用方负责平台名合法性校验。
    """
    was_enabled = platform_name not in combined_disabled_platforms(group_key)
    target = _DISABLED_PLATFORMS_DICT.setdefault(group_key, set())
    if enabled:
        target.discard(platform_name)
    else:
        target.add(platform_name)
    if not target:
        _DISABLED_PLATFORMS_DICT.pop(group_key, None)
    save_disabled_platforms()
    return was_enabled != enabled


def set_all_platforms_enabled(group_key: str, enabled: bool) -> bool:
    """整体开关 ``group_key``（可为全局通配键）的全部平台，返回是否产生变更。

    ``enabled=True`` 清空该键的全部定制（含从通配键清空全局关闭集合）；
    ``enabled=False`` 置为全平台关闭。
    """
    if enabled:
        if group_key not in _DISABLED_PLATFORMS_DICT:
            return False
        del _DISABLED_PLATFORMS_DICT[group_key]
    else:
        if group_key in _DISABLED_PLATFORMS_DICT and _DISABLED_PLATFORMS_DICT[group_key] == _ALL_PLATFORMS:
            return False
        _DISABLED_PLATFORMS_DICT[group_key] = _ALL_PLATFORMS.copy()
    save_disabled_platforms()
    return True


def set_group_disabled_platforms(group_key: str, platforms: set[str]) -> bool:
    """整组替换 ``group_key`` 的定制关闭集合（白名单过滤后），返回是否变更。

    管理页「编辑本群」的落点：一次替换一次落盘，避免逐平台 N 次写盘；
    空集合等价于无定制，整键移除。
    """
    normalized = {p for p in platforms if p in _ALL_PLATFORMS}
    if normalized == _DISABLED_PLATFORMS_DICT.get(group_key, set()):
        return False
    if normalized:
        _DISABLED_PLATFORMS_DICT[group_key] = normalized
    else:
        _DISABLED_PLATFORMS_DICT.pop(group_key, None)
    save_disabled_platforms()
    return True


def migrate_old_data() -> None:
    """迁移旧版本的禁用群组数据（disabled_groups.json → disabled_platforms.json）"""
    old_path = pconfig.data_dir / "disabled_groups.json"
    if not old_path.exists():
        return
    old_data: Any = load_json_or(old_path, [], context="旧版禁用群组数据迁移")
    if isinstance(old_data, list) and old_data:
        # 旧数据语义为整群禁用 → 迁移为禁用所有平台
        for group_key in old_data:
            _DISABLED_PLATFORMS_DICT[str(group_key)] = _ALL_PLATFORMS.copy()
        save_disabled_platforms()
    old_path.unlink()


# 在模块加载时执行迁移
migrate_old_data()
