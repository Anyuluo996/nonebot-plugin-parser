# 导出所有 Parser 类（逐个隔离导入：任一平台模块导入失败只跳过该平台，
# 其余平台照常注册 —— 不再让整个插件加载失败、25 个平台一起消失）
# 注意：base 必须最先导入，其他平台解析器都依赖它（ruff isort 会打乱顺序，故禁用排序）
import importlib

from nonebot import logger

from .base import BaseParser as BaseParser
from ..utils import is_module_available

_FAILED_PARSERS: dict[str, str] = {}
"""导入失败的解析器模块 -> 失败原因。启动检查 _check_parser_imports 据此汇总打 ERROR，
导入隔离不能掩盖真实的依赖损坏（缺包/装包失败要有地方看得见）。"""


def _import_parser(module: str, attr: str) -> type[BaseParser] | None:
    """导入单个解析器类。失败只跳过该平台，其余平台不受影响。

    半成品防护：模块可能在某个类定义**之后**才抛异常（如模块级初始化炸了），此时
    该类已经过 ``__init_subclass__`` 进入 ``_registry``，须按模块前缀清出 —— 不然
    一个没完成模块级初始化的解析器会参与匹配与实例化。
    """
    try:
        return getattr(importlib.import_module(f".{module}", __name__), attr)
    except Exception as e:
        _FAILED_PARSERS[module] = f"{type(e).__name__}: {e}"
        BaseParser.unregister_module(f"{__name__}.{module}")
        logger.opt(exception=True).error(f"解析器 {module} 导入失败, 该平台已跳过")
        return None


NGAParser = _import_parser("nga", "NGAParser")
BuffParser = _import_parser("buff", "BuffParser")
HupuParser = _import_parser("hupu", "HupuParser")
IlluParser = _import_parser("illu", "IlluParser")
AcfunParser = _import_parser("acfun", "AcfunParser")
KuGouParser = _import_parser("kugou", "KuGouParser")
PixivParser = _import_parser("pixiv", "PixivParser")
TiebaParser = _import_parser("tieba", "TiebaParser")
WeiBoParser = _import_parser("weibo", "WeiBoParser")
ZhiHuParser = _import_parser("zhihu", "ZhiHuParser")
DouyinParser = _import_parser("douyin", "DouyinParser")
HeyBoxParser = _import_parser("heybox", "HeyBoxParser")
HongguoParser = _import_parser("hongguo", "HongguoParser")
LofterParser = _import_parser("lofter", "LofterParser")
CoolapkParser = _import_parser("coolapk", "CoolapkParser")
DuiTangParser = _import_parser("duitang", "DuiTangParser")
NCMParser = _import_parser("netease", "NCMParser")
QSMusicParser = _import_parser("qsmusic", "QSMusicParser")

# QQ 音乐解析的可选增强引擎缺失时不影响插件加载（api.py 会自动回退内置实现）；
# 外部主依赖 qqmusic-api-python 缺失时只损失 QQ 音乐平台，其余照常启动。
QQMusicParser = _import_parser("qqmusic", "QQMusicParser")

TwitterParser = _import_parser("x", "TwitterParser")
BilibiliParser = _import_parser("bilibili", "BilibiliParser")
KuaiShouParser = _import_parser("kuaishou", "KuaiShouParser")
TelegramParser = _import_parser("telegram", "TelegramParser")
XiaoHongShuParser = _import_parser("xiaohongshu", "XiaoHongShuParser")

from ..download import YTDLP_DOWNLOADER

# tiktok / youtube 依赖 yt-dlp 二进制，缺失时连模块都不导入，注册表自然缺席
if YTDLP_DOWNLOADER is not None:
    TikTokParser = _import_parser("tiktok", "TikTokParser")
    YouTubeParser = _import_parser("youtube", "YouTubeParser")

# QQ 音乐解析可用性哨兵。旧实现是"顶层 import 成功即 True"——死代码：qqmusic 的
# 外部依赖全部在函数内导入，顶层永远捕不到缺包，缺包时点歌照样炸。类本身导入成功
# 只是底线，真正决定可用性的是运行时才 import 的 qqmusic-api-python。
_QQMUSIC_AVAILABLE = QQMusicParser is not None and is_module_available("qqmusic_api")

# Parser 注册表：从 BaseParser._registry 自动派生（__init_subclass__ 注册时自带
# platform.name）。新增 parser 只要定义 platform 并被 import 到这里即生效，
# 无需再手工登记；可选依赖不可用而未 import 的 parser（如 qqmusic 缺包、
# tiktok/youtube 缺 ytdlp）自然缺席。必须在全部解析器导入完成后派生。
PARSERS: dict[str, type[BaseParser]] = {str(cls.platform.name): cls for cls in BaseParser.get_all_subclass()}

from .base import handle
from .data import (
    Author,
    Platform,
    ParseResult,
    AudioContent,
    ImageContent,
    VideoContent,
    DynamicContent,
)

__all__ = [
    "PARSERS",
    "AudioContent",
    "Author",
    "BaseParser",
    "DynamicContent",
    "ImageContent",
    "ParseResult",
    "Platform",
    "VideoContent",
    "handle",
]
