"""运行时配置覆盖层：Web 管理页写入的「.env 之外的热改配置」。

``.env`` 不应被插件反向改写（改了会和部署工具/环境变量互相踩），但管理页改的
配置又必须跨重启存活，故单独落一层 ``data_dir/runtime_overrides.json``：

- **写入**（管理页 ``PUT /parser/admin/api/config``）：白名单校验 → 整模型
  重新验证（复用 pydantic 的 Field 约束，如 ``ge=1``）→ 逐键 ``setattr`` 到
  pconfig → 落盘；
- **应用**（``config.py`` 在 ``pconfig`` 创建后调用 :func:`apply_saved_overrides`）：
  读盘 → 同一套校验 → ``setattr``，任何后续导入方看到的都是覆盖后的值；
  文件损坏/键非法/值非法只 warning 并跳过该键，绝不炸启动（与 ``persist.py``
  的容错读同一哲学）。

白名单只收**调用点逐次读 pconfig** 的运行时安全字段：布尔开关与数值上限类。
启动期行为字段（``parser_api_*`` / ``parser_render_type`` / 前缀类 / 凭据类）
一律不收——改了也不会按预期生效（注册已定、浏览器已建），落进白名单只会
制造「改了没反应」的错觉。凭据类永不出现在管理页。

注意：模块顶层**只 import 标准库**——``config.py`` 在创建 ``pconfig`` 后模块级
导入本模块，任何插件内模块级反向依赖都会成环（import graph 规则①）。
"""

import json
import math
from typing import Any
from pathlib import Path

# 覆盖层白名单：字段名 → 管理页展示类型（bool 开关 / number 数值）。
# 逐项依据：这些字段的全部消费点都在调用时读 ``pconfig.X``（渲染/下载/解析/
# 定时 job 逐次读），无启动期捕获，运行时修改即生效；约束由 Config 的 Field
# 定义在整模型验证时强制。
OVERRIDE_ALLOWLIST: dict[str, str] = {
    # ── 行为开关 ──
    "parser_reaction_enabled": "bool",
    "parser_append_url": "bool",
    "parser_need_forward_contents": "bool",
    "parser_need_upload": "bool",
    "parser_use_base64": "bool",
    "parser_pixivR18": "bool",
    "parser_parse_coalesce": "bool",
    "parser_failure_retry_enabled": "bool",
    "parser_douyin_note_slideshow": "bool",
    "parser_douyin_cdn_via_proxy": "bool",
    "parser_screenshot": "bool",
    "parser_screenshot_full_page": "bool",
    # ── 数值上限 / 超时 ──
    "parser_max_size": "number",
    "parser_duration_maximum": "number",
    "parser_cache_max_size_mb": "number",
    "parser_video_send_timeout": "number",
    "parser_parse_timeout": "number",
    "parser_parse_retry_max": "number",
    "parser_parse_retry_delay": "number",
    "parser_failure_retry_max": "number",
    "parser_douyin_slideshow_per_image": "number",
    "parser_douyin_slideshow_max_duration": "number",
    "parser_douyin_slideshow_timeout": "number",
}

_OVERRIDES_FILENAME = "runtime_overrides.json"

# 启动期（应用覆盖前）的白名单字段值快照 = .env / 环境变量层面的原始值。
# 管理页「恢复默认」（移除覆盖）时用它把内存值一并拨回去——pconfig 内存值
# 已被覆盖，没法自己还原，必须在覆盖前留底。仅白名单字段，量小无负担。
_ENV_BASELINE: dict[str, Any] = {}


def overrides_path(data_dir: Path) -> Path:
    """覆盖层落盘路径（跟随插件 data_dir，测试可指向 tmp_path）。"""
    return data_dir / _OVERRIDES_FILENAME


def _load_raw(path: Path) -> dict[str, Any]:
    """读盘 + 容错：文件缺失/损坏/非 dict 一律按空处理。"""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return data


def _validated_updates(pconfig: Any, updates: dict[str, Any]) -> dict[str, Any]:
    """把 ``updates`` 过白名单后经整模型重新验证，返回 {键: 已验证值}。

    复用 Config 的 Field 约束（ge/le 等）：单键校验拿不到这些约束，整模型
    ``model_validate`` 可以。任何键非法/值非法抛 ``ValueError``（管理页转 422）。
    数值键额外要求有限数：Starlette 的 json 解析接受 ``Infinity``/``NaN`` 字面量，
    ge 约束对 inf 判真会穿过校验落盘（Python 扩展 JSON 语法），等于管理员自伤。
    """
    unknown = [k for k in updates if k not in OVERRIDE_ALLOWLIST]
    if unknown:
        raise ValueError(f"不在可修改白名单内的配置键: {', '.join(sorted(unknown))}")
    for k, v in updates.items():
        if OVERRIDE_ALLOWLIST[k] == "number" and isinstance(v, (int, float)) and not math.isfinite(v):
            raise ValueError(f"{k} 的值必须是有限数（收到 {v!r}）")
    merged = {**pconfig.model_dump(), **updates}
    try:
        fresh = type(pconfig).model_validate(merged)
    except Exception as e:
        raise ValueError(f"配置值未通过校验: {e}") from e
    return {k: getattr(fresh, k) for k in updates}


def apply_updates(pconfig: Any, updates: dict[str, Any], path: Path) -> dict[str, Any]:
    """校验 → 留底基线 → 逐键热改 pconfig → 合并落盘。返回最终生效的覆盖层。

    pconfig 是 pydantic v2 默认配置（未 freeze、未开 validate_assignment），
    ``setattr`` 即时生效且不做二次校验——校验已由整模型验证完成。首次覆盖某键
    时留底 .env 值（启动时文件可能为空、``apply_saved_overrides`` 未留底），
    「恢复默认」才能把内存值拨回去。落盘走原子写（进程崩溃不截断覆盖层）。
    """
    validated = _validated_updates(pconfig, updates)
    for key in validated:
        _ENV_BASELINE.setdefault(key, getattr(pconfig, key))
    saved = _load_raw(path)
    saved.update(validated)
    path.parent.mkdir(parents=True, exist_ok=True)
    from .persist import atomic_write_json

    atomic_write_json(path, saved)
    for key, value in validated.items():
        setattr(pconfig, key, value)
    return saved


def remove_overrides(pconfig: Any, keys: list[str], path: Path) -> dict[str, Any]:
    """移除覆盖（回落 .env 原值）：落盘剔除 + 按启动期基线恢复内存值。

    内存值无法从 pconfig 自身还原（已被覆盖），回落值取 :func:`apply_saved_overrides`
    启动留底 / :func:`apply_updates` 首改留底的 ``_ENV_BASELINE``；
    基线缺失（旧版本覆盖后升级的存量文件）则仅落盘、重启后生效。
    """
    saved = _load_raw(path)
    for key in keys:
        if key not in OVERRIDE_ALLOWLIST:
            raise ValueError(f"不在可修改白名单内的配置键: {key}")
        saved.pop(key, None)
    path.parent.mkdir(parents=True, exist_ok=True)
    from .persist import atomic_write_json

    atomic_write_json(path, saved)
    for key in keys:
        if key in _ENV_BASELINE:
            setattr(pconfig, key, _ENV_BASELINE[key])
    return saved


def apply_saved_overrides(pconfig: Any) -> list[str]:
    """启动时应用已保存的覆盖层（``config.py`` 在创建 pconfig 后调用）。

    逐键独立处理：单键损坏只跳过该键并 warning，不影响其余键与启动流程。
    返回实际应用的键列表（供启动日志）。
    """
    from nonebot import logger

    path = overrides_path(pconfig.data_dir)
    saved = _load_raw(path)
    if not saved:
        return []
    # 覆盖前留底 .env 原值：管理页「恢复默认」依赖它把内存值拨回去
    for key in OVERRIDE_ALLOWLIST:
        _ENV_BASELINE[key] = getattr(pconfig, key)
    applied: list[str] = []
    for key, value in saved.items():
        if key not in OVERRIDE_ALLOWLIST:
            logger.warning(f"runtime_overrides 含白名单外键 {key}，已忽略（建议清理该文件）")
            continue
        try:
            validated = _validated_updates(pconfig, {key: value})
        except ValueError:
            logger.warning(f"runtime_overrides 中 {key} 的值未通过校验，已忽略")
            continue
        setattr(pconfig, key, validated[key])
        applied.append(key)
    if applied:
        logger.info(f"已应用运行时配置覆盖: {', '.join(sorted(applied))}")
    return applied


def list_overrides(pconfig: Any) -> dict[str, Any]:
    """管理页展示用：白名单字段的当前生效值 + 是否被覆盖层接管 + .env 基线值。"""
    saved = _load_raw(overrides_path(pconfig.data_dir))
    return {
        key: {
            "type": kind,
            "value": getattr(pconfig, key),
            "overridden": key in saved,
            "env_value": _ENV_BASELINE.get(key, getattr(pconfig, key)),
            "raw": saved.get(key),
        }
        for key, kind in OVERRIDE_ALLOWLIST.items()
    }
