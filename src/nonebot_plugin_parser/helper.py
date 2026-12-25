import asyncio
from typing import Any, Literal
from pathlib import Path
from functools import wraps
from collections.abc import Callable, Sequence, Awaitable

from nonebot import logger
from nonebot.matcher import current_bot, current_event
from nonebot.adapters import Event
from nonebot_plugin_alconna import SupportAdapter, uniseg
from nonebot_plugin_alconna.uniseg import (
    File,
    Text,
    Image,
    Video,
    Voice,
    Segment,
    Reference,
    CustomNode,
    UniMessage,
)

from .config import pconfig

ForwardNodeInner = str | Segment | UniMessage
"""转发消息节点内部允许的类型"""

FORWARD_NODE_BATCH_SIZE = 10
"""单个合并转发卡片的最大节点数。

单个 WS 请求携带全部节点时，大媒体（渲染长图切片等）的 base64 会撞协议端
硬上限（napcat 给 WS 硬编码 maxPayload=50MiB，超限直接断连且该消息丢失，
2026-10-28 线上 事故）；拆批后单请求体积可控，失败重试/降级直发的代价也小。
"""

EMOJI_MAP = {
    "fail": "❌",
    "resolving": "👀",
    "done": "🎉",
}
"""非 QQ 适配器的表情回应 unicode 回退。

QQ/OneBot 路径的图标由 ``parser_reaction_emojis`` 配置（管理页可视化选择，
QQ 小表情 id 或 unicode 码点十进制串），不再走本表。"""


class UniHelper:
    @staticmethod
    def construct_forward_message(
        segments: Sequence[ForwardNodeInner],
        user_id: str | None = None,
    ) -> Reference:
        """构造转发消息"""
        if user_id is None:
            user_id = current_bot.get().self_id

        nodes: list[CustomNode] = []
        for seg in segments:
            if isinstance(seg, str):
                content = UniMessage([Text(seg)])
            elif isinstance(seg, Segment):
                content = UniMessage([seg])
            else:
                content = seg
            node = CustomNode(uid=user_id, name=pconfig.nickname, content=content)
            nodes.append(node)

        return Reference(nodes=nodes)

    @staticmethod
    def construct_forward_messages(
        segments: Sequence[ForwardNodeInner],
        batch_size: int = FORWARD_NODE_BATCH_SIZE,
        user_id: str | None = None,
    ) -> list[Reference]:
        """构造分批合并转发：节点按 batch_size 拆成多张卡片，每张独立发送/重试/降级。

        batch_size <= 0 时不分批，全部节点进单张卡片。
        """
        if batch_size <= 0:
            return [UniHelper.construct_forward_message(segments, user_id=user_id)]
        return [
            UniHelper.construct_forward_message(segments[i : i + batch_size], user_id=user_id)
            for i in range(0, len(segments), batch_size)
        ]

    @staticmethod
    def extract_forward_nodes(message: UniMessage[Any]) -> list[UniMessage[Any]]:
        """拆解合并转发消息为节点内容列表, 用于合并转发失败后降级直接发送。

        遍历消息中的所有 Reference 段, 提取每个 CustomNode 的 content (UniMessage);
        非 Reference 段原样返回。返回值可直接逐条 send(), 避开协议端对合并转发的
        兼容性问题 (如 NTQQ sendMsg 超时)。

        注: alconna 的 Reference.nodes property 在构造后可能为 None,
        真实节点数据存储在 _children (alconna 内部 exporter 也用此模式访问)。
        """
        flattened: list[UniMessage[Any]] = []
        for seg in message:
            if isinstance(seg, Reference):
                nodes = getattr(seg, "_children", None) or getattr(seg, "nodes", None) or []
                for node in nodes:
                    content = getattr(node, "content", None)
                    if content:
                        flattened.append(content)
            else:
                flattened.append(UniMessage([seg]))
        return flattened

    @staticmethod
    async def img_seg(
        file: Path | bytes,
    ) -> Image:
        """图片 Seg

        base64 形态的磁盘读走 ``asyncio.to_thread``：文件最大可达
        ``parser_max_size``（默认 90MB），同步 read_bytes 会把事件循环
        （所有适配器/定时任务/并发解析）阻塞数秒（同 renders/base.py 的口径）。
        """
        if isinstance(file, bytes):
            return Image(raw=file)

        if pconfig.use_base64:
            return Image(raw=await asyncio.to_thread(file.read_bytes))
        else:
            return Image(path=file)

    @staticmethod
    async def record_seg(audio_path: Path) -> Voice:
        """语音 Seg（base64 读盘同 img_seg 走 to_thread）"""
        if pconfig.use_base64:
            return Voice(raw=await asyncio.to_thread(audio_path.read_bytes))
        else:
            return Voice(path=audio_path)

    @classmethod
    async def video_seg(cls, video_path: Path) -> Video | File | Text:
        """视频 Seg"""
        # 检测文件大小
        file_size_byte_count = int(video_path.stat().st_size)
        # 阈值跟随 parser_max_size（MB），与下载层上限保持同一口径：
        # 超过它的文件本就被下载层拦截，这里只兜住历史缓存/旁路写入的超限文件，
        # 改配置后不再出现「下载层放行、发送层却按 100MB 硬编码」的口径分裂。
        max_size_bytes = pconfig.max_size * 1024 * 1024
        if file_size_byte_count == 0:
            return Text("视频为空文件")
        elif file_size_byte_count > max_size_bytes:
            # 转为文件 Seg
            return await cls.file_seg(video_path, display_name=video_path.name)
        else:
            if pconfig.use_base64:
                return Video(raw=await asyncio.to_thread(video_path.read_bytes))
            else:
                return Video(path=video_path)

    @staticmethod
    async def file_seg(
        file: Path,
        display_name: str | None = None,
    ) -> File:
        """文件 Seg（base64 读盘同 img_seg 走 to_thread）"""
        if not display_name:
            display_name = file.name

        if pconfig.use_base64:
            return File(raw=await asyncio.to_thread(file.read_bytes), name=display_name)
        else:
            return File(path=file, name=display_name)

    @classmethod
    async def message_reaction(
        cls,
        event: Event,
        status: Literal["fail", "resolving", "done"],
    ) -> None:
        """发送消息回应"""
        message_id = uniseg.get_message_id(event)
        target = uniseg.get_target(event)

        if target.adapter in (SupportAdapter.onebot11, SupportAdapter.qq):
            # QQ 小表情/码点 id 来自配置（管理页「表情回应」卡片）；EMOJI_MAP 仅管 unicode 回退
            emoji = pconfig.reaction_emojis.get(status) or EMOJI_MAP[status]
        else:
            emoji = EMOJI_MAP[status]

        try:
            await uniseg.message_reaction(emoji, message_id=message_id)
        except Exception:
            logger.debug(f"reaction {emoji} to {message_id} failed, maybe not support")

    @classmethod
    def with_reaction(cls, func: Callable[..., Awaitable[Any]]):
        """自动回应装饰器（parser_reaction_enabled=false 时不做任何回应）"""

        @wraps(func)
        async def wrapper(*args, **kwargs):
            if not pconfig.reaction_enabled:
                return await func(*args, **kwargs)
            event = current_event.get()
            await cls.message_reaction(event, "resolving")

            try:
                result = await func(*args, **kwargs)
            except Exception:
                await cls.message_reaction(event, "fail")
                raise

            await cls.message_reaction(event, "done")
            return result

        return wrapper
