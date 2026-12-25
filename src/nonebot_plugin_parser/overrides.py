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

import re
import json
import math
from typing import Any
from pathlib import Path
from collections.abc import Callable

# 覆盖层白名单：字段名 → 管理页展示类型。
# kind: bool 开关 / number 数值 / string 文本 / enum 单选(选项见 ENUM_OPTION_PROVIDERS)
#       / list 列表(页面逗号分隔编辑, 服务端收数组或逗号串)。
# 逐项依据：这些字段的全部消费点都在调用时读 ``pconfig.X``（渲染/下载/解析/
# 定时 job/缓存键计算逐次读），无启动期捕获，运行时修改即生效。
# 已核实排除（改了不生效，宁缺勿滥）：parser_api_max_concurrent（模块级
# Semaphore 冻结）、parser_emoji_style/cdn（ClassVar 导入期求值）、
# parser_proxy/verify_ssl（下载器缓存 client 已烤入）、parser_render_type
# （渲染后端启动期初始化）、parser_failure_retry_interval（apscheduler 烤入）。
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
    "parser_rcache_ttl": "number",
    "parser_api_task_ttl": "number",
    "parser_api_media_quota_mb": "number",
    "parser_api_media_sig_ttl": "number",
    # ── 文本 ──
    "parser_force_prefix": "string",
    "parser_tdl_ns": "string",
    # ── 枚举 / 列表 / 映射 ──
    "parser_bili_video_quality": "enum",
    "parser_bili_video_codes": "list",
    "parser_rcache_skip_keywords": "list",
    "parser_reaction_emojis": "dict",
}

_ENUM_OPTION_PROVIDERS: dict[str, Callable[[], list[str]]] = {
    "parser_bili_video_quality": lambda: _enum_names("parser_bili_video_quality"),
    "parser_bili_video_codes": lambda: _enum_names("parser_bili_video_codes"),
}

_enum_members_cache: dict[str, list[Any]] = {}


def _enum_members(key: str) -> list[Any]:
    """取枚举字段的可选成员（懒导入 + 进程内缓存；overrides 顶层不依赖三方库）。"""
    if key not in _enum_members_cache:
        if key == "parser_bili_video_quality":
            from bilibili_api.video import VideoQuality

            _enum_members_cache[key] = list(VideoQuality)
        elif key == "parser_bili_video_codes":
            from bilibili_api.video import VideoCodecs

            _enum_members_cache[key] = list(VideoCodecs)
        else:
            raise ValueError(f"字段 {key} 不是枚举类型")
    return _enum_members_cache[key]


def _enum_names(key: str) -> list[str]:
    return [m.name for m in _enum_members(key)]


def _enum_by_name(key: str, name: str) -> Any:
    """按成员名（大小写不敏感）取枚举成员，找不到返回 None。"""
    lowered = name.strip().lower()
    for m in _enum_members(key):
        if m.name.lower() == lowered:
            return m
    return None


def _codes_by_short_name(short: str) -> Any:
    """B站编码的短名匹配（'av01'/'hvc' 等 value 片段），对齐 config.py 的容错口径。"""
    from bilibili_api.video import VideoCodecs

    lowered = short.strip().lower()
    for c in VideoCodecs:
        if c.name.lower() == lowered:
            return c
    for c in VideoCodecs:
        value = c.value if isinstance(c.value, tuple) else (c.value,)
        if any(isinstance(p, str) and p.lower() == lowered for p in value):
            return c
    return None


def _coerce_in(key: str, value: Any) -> Any:
    """把管理页送来的 JSON 形态（成员名/逗号串）转成 Config 字段接受的原生形态。

    枚举成员 pydantic 只按 value 校验，名称必须在此显式转换；list 字段同时
    接受数组与逗号分隔串（页面编辑器形态）。
    """
    if key == "parser_bili_video_quality":
        if isinstance(value, str):
            member = _enum_by_name(key, value)
            if member is None:
                raise ValueError(f"parser_bili_video_quality 无效选项: {value}")
            return member
        return value
    if key == "parser_bili_video_codes":
        items = value if isinstance(value, list) else str(value).split(",")
        members: list[Any] = []
        for item in items:
            if isinstance(item, str):
                member = _enum_by_name(key, item) or _codes_by_short_name(item)
                if member is None:
                    raise ValueError(f"parser_bili_video_codes 无效编码: {item}")
                members.append(member)
            else:
                members.append(item)
        return members
    if key == "parser_rcache_skip_keywords":
        items = value if isinstance(value, list) else str(value).split(",")
        return [s.strip() for s in items if str(s).strip()]
    if key == "parser_reaction_emojis":
        # 交互路径从严：非数字 id 直接 422（.env 路径的容错归一在 config validator）
        if isinstance(value, str):
            value = json.loads(value)  # JSONDecodeError 是 ValueError 子类 → 422
        if not isinstance(value, dict):
            raise ValueError("parser_reaction_emojis 需要 {状态: 表情id} 的 dict 形态")
        normalized: dict[str, str] = {}
        for status in ("fail", "resolving", "done"):
            if status not in value:
                continue  # 缺键由 pydantic validator 回落默认
            raw = str(value[status]).strip()
            if not raw.isdigit():
                raise ValueError(f"parser_reaction_emojis.{status} 必须是数字表情 id（收到 {raw!r}）")
            normalized[status] = raw
        return normalized
    if key == "parser_force_prefix":
        return str(value).strip()
    if key == "parser_tdl_ns":
        # 消费点会拼进子进程 argv 与 Path(tdl 会话目录)，收紧字符集禁路径语义
        # 与前置 -/.（防 argv flag 形态与目录级 ..，纯纵深）
        ns = str(value).strip()
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", ns) or ns.startswith(("-", ".")) or "/" in ns or "\\" in ns:
            raise ValueError("parser_tdl_ns 仅允许字母/数字/点/下划线/连字符（≤64 字符，禁路径分隔符与前导 -/.）")
        return ns
    return value


def _json_safe(value: Any) -> Any:
    """落盘/出 API 的 JSON 安全形态：枚举成员 → 成员名（与 _coerce_in 逆变换）。"""
    if hasattr(value, "name") and hasattr(type(value), "__members__"):
        return str(value.name)
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_json_safe(v) for v in value]
    if isinstance(value, tuple):
        return [_json_safe(v) for v in value]
    return value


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
    """把 ``updates`` 过白名单 → 原生形态 coercion → 整模型重新验证。

    复用 Config 的 Field 约束（ge/le 等）：单键校验拿不到这些约束，整模型
    ``model_validate`` 可以。任何键非法/值非法抛 ``ValueError``（管理页转 422）。
    数值键额外要求有限数：Starlette 的 json 解析接受 ``Infinity``/``NaN`` 字面量，
    ge 约束对 inf 判真会穿过校验落盘（Python 扩展 JSON 语法），等于管理员自伤。
    """
    unknown = [k for k in updates if k not in OVERRIDE_ALLOWLIST]
    if unknown:
        raise ValueError(f"不在可修改白名单内的配置键: {', '.join(sorted(unknown))}")
    coerced = {k: _coerce_in(k, v) for k, v in updates.items()}
    for k, v in coerced.items():
        if OVERRIDE_ALLOWLIST[k] == "number" and isinstance(v, (int, float)) and not math.isfinite(v):
            raise ValueError(f"{k} 的值必须是有限数（收到 {v!r}）")
    merged = {**pconfig.model_dump(), **coerced}
    try:
        fresh = type(pconfig).model_validate(merged)
    except Exception as e:
        raise ValueError(f"配置值未通过校验: {e}") from e
    return {k: getattr(fresh, k) for k in coerced}


def apply_updates(pconfig: Any, updates: dict[str, Any], path: Path) -> dict[str, Any]:
    """校验 → 留底基线 → 逐键热改 pconfig → 合并落盘。返回最终生效的覆盖层。

    pconfig 是 pydantic v2 默认配置（未 freeze、未开 validate_assignment），
    ``setattr`` 即时生效且不做二次校验——校验已由整模型验证完成。首次覆盖某键
    时留底 .env 值（启动时文件可能为空、``apply_saved_overrides`` 未留底），
    「恢复默认」才能把内存值拨回去。落盘走原子写（进程崩溃不截断覆盖层），
    枚举成员以成员名落盘（``_json_safe``，与 ``_coerce_in`` 互逆）。
    """
    validated = _validated_updates(pconfig, updates)
    for key in validated:
        _ENV_BASELINE.setdefault(key, getattr(pconfig, key))
    saved = _load_raw(path)
    saved.update({k: _json_safe(v) for k, v in validated.items()})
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
    """管理页展示用：白名单字段的当前生效值 + 是否被覆盖层接管 + .env 基线值。

    值经 :func:`_json_safe`（枚举成员 → 成员名，页面可直接编辑并原样回送）；
    enum/list 字段附 ``options`` 供前端渲染下拉/提示。
    """
    saved = _load_raw(overrides_path(pconfig.data_dir))
    out: dict[str, Any] = {}
    for key, kind in OVERRIDE_ALLOWLIST.items():
        entry: dict[str, Any] = {
            "type": kind,
            "value": _json_safe(getattr(pconfig, key)),
            "overridden": key in saved,
            "env_value": _json_safe(_ENV_BASELINE.get(key, getattr(pconfig, key))),
            "raw": saved.get(key),
        }
        if key in _ENUM_OPTION_PROVIDERS:
            entry["options"] = _ENUM_OPTION_PROVIDERS[key]()
        out[key] = entry
    return out
