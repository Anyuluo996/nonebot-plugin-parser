"""解析器运行态注册表（中立模块）。

从 ``matchers/__init__.py`` 下沉而来（与 :mod:`platform_switch` 同一理由）：
``api/runner``、``failure_retry``、``parsers/base``（短链跨 parser 路由）都需要访问
运行态注册表，而这些模块不应反向依赖 matchers（触发层）——曾经 ``api/runner`` 顶层
import matchers，让整个 api 包都背上了触发层依赖。本模块只承载"keyword → parser
实例"的存储与查找，不 import 任何 matcher；``matchers/__init__`` re-export 这些符号
（同一对象）并保留建 matcher 等触发层职责，外部导入路径与测试 monkeypatch 点不变。
"""

from typing import TypeVar

from nonebot import logger

from .base import BaseParser, ParseException
from ..config import pconfig

T = TypeVar("T", bound=BaseParser)

# 关键词 -> Parser 运行态实例映射（register_parser_instances 在启动时填充）
KEYWORD_PARSER_MAP: dict[str, BaseParser] = {}

_INSTANCES_REGISTERED = False
"""幂等哨兵：register_parser_instances 只真正执行一次（重复调用返回上次结果）。"""

_INSTANTIATED_CLASSES: list[type[BaseParser]] = []
"""register_parser_instances 实例化成功的解析器类，供触发层建 keyword matcher。"""


def _get_enabled_parser_classes() -> list[type[BaseParser]]:
    disabled_platforms = set(pconfig.disabled_platforms)
    all_subclass = BaseParser.get_all_subclass()
    return [_cls for _cls in all_subclass if _cls.platform.name not in disabled_platforms]


def get_parser(keyword: str) -> BaseParser:
    return KEYWORD_PARSER_MAP[keyword]


def get_parser_by_type(parser_type: type[T] | None) -> T:
    """按 Parser 类在运行态实例里查找（同一类注册多个 keyword 时实例共享，按 id 去重）。

    ``parser_type`` 为 ``None``（该解析器模块导入失败，见 ``parsers._FAILED_PARSERS``）
    时抛 ``ValueError`` —— 调用方（bm / ym / blogin / 点歌）据此给用户可读提示，
    而不是让 ``isinstance(x, None)`` 之类的 TypeError 以未捕获异常冒出。
    """
    if parser_type is None:
        raise ValueError("该平台解析器不可用（模块导入失败或平台已被关闭）")
    seen: set[int] = set()
    for parser in KEYWORD_PARSER_MAP.values():
        if id(parser) in seen:
            continue
        seen.add(id(parser))
        if isinstance(parser, parser_type):
            return parser
    raise ValueError(f"未找到类型为 {parser_type} 的 parser 实例")


def find_parser_for_url(url: str) -> BaseParser | None:
    """遍历已注册 parser 实例，找第一个 search_url 能匹配该 url 的；无匹配返回 None。

    直接复用 ``KEYWORD_PARSER_MAP`` 里运行态的 parser 实例（与用户消息走的是同一批），
    而非另起 ``parser_cls()``。这样凭据缓存（如 BilibiliParser._credential）、cookies
    文件、连接池在主流程与旁路流程（failure_retry 重试 / api 异步任务）间共享，
    避免重复加载凭据 / 并发写同一 cookies 文件。
    """
    seen: set[int] = set()
    for parser in KEYWORD_PARSER_MAP.values():
        if id(parser) in seen:
            continue
        seen.add(id(parser))
        try:
            parser.search_url(url)  # 不匹配会抛 ParseException
            return parser
        except ParseException:
            continue
    return None


def register_parser_instances() -> list[type[BaseParser]]:
    """实例化已启用平台的 Parser 并登记进 ``KEYWORD_PARSER_MAP``（幂等）。

    从 ``matchers.register_parser_matcher`` 启动钩子拆出的实例化逻辑（注册表下沉，
    api / failure_retry 等旁路不再依赖触发层）。返回实例化成功的类列表供触发层建
    keyword matcher —— 实例化失败的平台不进注册表，也**不能**进 matcher（否则
    keyword 命中后 ``get_parser`` 直接 KeyError）。每个解析器单独 try/except：
    单个平台实例化失败（如凭据文件损坏）只跳过该平台，不让整个启动失败（F10）。
    """
    global _INSTANCES_REGISTERED, _INSTANTIATED_CLASSES
    if _INSTANCES_REGISTERED:
        return _INSTANTIATED_CLASSES
    _INSTANCES_REGISTERED = True

    enabled_platforms: list[str] = []
    instantiated: list[type[BaseParser]] = []
    for cls in _get_enabled_parser_classes():
        try:
            parser = cls()
        except Exception:
            logger.opt(exception=True).error(f"解析器 {cls.__name__} 实例化失败, 该平台已跳过")
            continue
        instantiated.append(cls)
        enabled_platforms.append(parser.platform.display_name)
        for keyword, _ in cls._key_patterns:
            KEYWORD_PARSER_MAP[keyword] = parser
    logger.info(f"启用平台: {', '.join(sorted(enabled_platforms))}")

    _INSTANTIATED_CLASSES = instantiated
    return _INSTANTIATED_CLASSES
