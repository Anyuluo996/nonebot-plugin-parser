import re
import json
import math
import time
import secrets
from typing import ClassVar
from dataclasses import dataclass

from nonebot import logger

from . import appapi, websign
from ..base import (
    Platform,
    BaseParser,
    ParseResult,
    PlatformEnum,
    ParseException,
    handle,
)
from ..data import ImageContent, DynamicContent
from ._abogus import ABogus
from ...exception import TipException

# PC web 详情接口
_DETAIL_URL = "https://www.douyin.com/aweme/v1/web/aweme/detail/"

# 直播间信息接口 (webcast reflow)。匿名直连可用, 无需签名/cookie/ttwid
# (2026-11-06 / 2026-12-19 线上容器网络栈实测)。只认**真实 room_id** (19 位,
# 即 reflow 分享链落点路径里的数字); 网页端短号 web_rid (live.douyin.com/<数字>)
# 传进来一律 10011 Request params error, 补 a_bogus / cookie / sec_user_id 也
# 不认 (2026-12-19 实测)。仅取房间信息与封面, 不取直播流。
_LIVE_INFO_URL = "https://webcast.amemv.com/webcast/room/reflow/info/"
_LIVE_INFO_PARAMS: dict[str, str] = {
    "type_id": "0",
    "live_id": "1",
    "app_id": "1128",
}

# 网页端直播间页面: web_rid → 真实 room_id 的唯一免签名来源 (web/enter 接口
# 须签名 + 有效 msToken, 匿名空 body)。房间数据不在 RENDER_DATA, 而在流式分片
# self.__pace_f.push([1, "<行文本>"]) 里: 参数是 JSON 数组字面量, 1 类分片文本
# 按序拼回一条流, 其中内嵌 JSON 的 roomInfo 即房间信息 (roomId = 真实 room_id,
# room = 房间主体, anchor = 主播)。匿名直连 200 (2026-12-19 容器实测)。
# 房间页不认真实 room_id (同样渲染占位), 只能用于 web_rid。
_LIVE_PAGE_URL = "https://live.douyin.com/"
# 只定位到数组左括号, 之后交给 JSON 解码器做括号配平 —— 不依赖调用后的收尾写法
_LIVE_PUSH_RE = re.compile(r"self\.__pace_f\.push\s*\(\s*(\[)")
# 只认 roomInfo 对象本身, 不要求它是 roomStore 的第一个键 (键序变了照样能取)
_LIVE_ROOMINFO_RE = re.compile(r'"roomInfo"\s*:\s*(\{)')
# 单页解码失败累计上限: 构造 JSON 解码错误要扫到出错位置, 海量坏分片是二次方开销
# 且同步阻塞事件循环, 超限即放弃 (按可重试失败处理)
_LIVE_MAX_DECODE_FAILURES = 50

# 已下播终态的 status 枚举 (直播中为 2)。刚下播的房间 status 可能仍是 2 而
# finish_time 已固定在结束时刻 (2026-11-06 实测); 但直播中的房间 finish_time
# 并非 0 —— 它跟随服务端时间滚动 (2026-12-19 实测 ≈ now-20s)。故先看 status,
# 再用 finish_time 距当前是否久远区分「直播中」与「刚下播」。
_LIVE_STATUS_ENDED = "4"
_LIVE_FINISH_STALE_SECONDS = 600

# reflow/info 的业务码: 10011 = Request params error, 即传入的不是它认的有效房间 ID
# (不存在的房间号 / 短号 web_rid / 缺参)。其余非 0 码不能当「不存在」—— 10033
# forbidden 的提示是 "Server upgrading. Please try again.", 2026-12-19 见于个别
# 已下播房间 (与出口 IP 无关, 同日新建的在播房间照常返回), 语义是拒绝访问而非无效 ID。
_LIVE_STATUS_INVALID_ID = "10011"

# 签名形态用的新版 UA，避免 COMMON_HEADER 里 2016 年的 Chrome/55 UBrowser
# 直接被抖音风控识别为异常客户端。仅作用于签名请求，不改全局 COMMON_HEADER
# （后者被各 parser / 下载器复用，贸然升级可能影响其它平台）。
_PC_WEB_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

# 抖音自家 SEO 爬虫 UA。detail 接口对 Bytespider 免 a_bogus 签名与登录态校验
# (2026-08-23 实测: 同机同 IP 仅换 UA, 免签名请求即返回完整 aweme_detail JSON,
# 浏览器 UA 则 200 + 空 body)。最后保险: 字节若给爬虫加反查校验此路即失效。
_BYTE_SPIDER_UA = "Mozilla/5.0 (compatible; Bytespider; spider-feedback@bytedance.com; +https://zhanzhang.toutiao.com/)"

# ABogus 签名器实例。内部状态在 get_value 调用时会 reset，实例可安全复用，
# 避免每次请求都重建对象（SM3 表/浏览器信息等初始化开销）。
_ABOGUS = ABogus()

# 签名形态的通用请求参数（仿抖音 web 端 getCommonData）。
# 这些字段会被 a_bogus 签名纳入计算，缺失会导致签名失效被风控返回空 body。
# 取值用常量而非动态读取 navigator.*，服务端仅做存在性 + 格式校验。
#
# version_code 单独提常量: open-api / Bytespider 两个免签名形态也必须携带
# (缺失会被服务端按过旧客户端处理, 把 desc 截断追加「版本过低」提示),
# 三处共用一份, 升级时不会漏改。
_VERSION_CODE = "170400"

_PC_WEB_COMMON_PARAMS: dict[str, str] = {
    "aid": "6383",
    "channel": "channel_pc_web",
    "device_platform": "webapp",
    "pc_client_type": "1",
    "pc_libra_divert": "Windows",
    "version_code": _VERSION_CODE,
    "version_name": "17.4.0",
    "cookie_enabled": "true",
    "browser_language": "zh-CN",
    "browser_platform": "Win32",
    "browser_name": "Edge",
    "browser_version": "132.0.0.0",
    "browser_online": "true",
    "engine_name": "Blink",
    "engine_version": "132.0.0.0",
    "os_name": "Windows",
    "os_version": "10",
    "cpu_core_num": "16",
    "device_memory": "8",
    "platform": "PC",
    "effective_type": "4g",
    "round_trip_time": "100",
    "screen_width": "2195",
    "screen_height": "1235",
}


async def _request_story_service(service: str, params: dict[str, str]) -> dict | None:
    """请求故事采集服务 (MuMu 模拟器 + frida 常驻管线), 任何失败返回 None。

    服务侧单次采集含模拟器驱动最长 ~90s, 客户端超时上限 95s —— 但会先用
    ``parser_parse_timeout`` 预算钳制（留 5s 给包装层）：默认 90s 的解析层
    先超时的话, 95s 的客户端请求只是白占并发窗口。
    服务走 easytier 内网, trust_env=False 绕开容器全局 http_proxy 环境变量
    (与 base.request / downloader 的项目约定一致)。
    """
    import httpx

    from ...config import pconfig

    budget = pconfig.parse_timeout
    timeout = 95.0 if budget <= 0 else max(5.0, min(95.0, budget - 5.0))

    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(timeout), trust_env=False) as client:
            resp = await client.get(f"{service}/story", params=params)
        data = resp.json()
    except Exception as e:
        logger.warning(f"douyin story service request failed ({service}): {e!r}")
        return None
    return data if isinstance(data, dict) else None


def _extract_live_roominfo(html: str, web_rid: str | None = None) -> dict | None:
    """从 ``live.douyin.com/<web_rid>`` 页面 HTML 提取内嵌的 ``roomInfo``。

    数据不在 RENDER_DATA, 而在流式分片 ``self.__pace_f.push([1, "<行文本>"])``:
    参数是 JSON 数组字面量, 1 类分片的文本按序拼回一条流 (一行可能被拆到多个分片),
    流里内嵌 JSON。布局默认态的 roomInfo 是空对象/占位, 真正的房间数据在靠后的
    路由分片: 优先取带 ``room`` 主体的, 都没有再取首个非空的 (占位)。给了
    ``web_rid`` 时跳过内嵌的其它房间 (带不同 web_rid 的不是本次请求的房间)。
    拿不到 (风控验证页 / 结构变更 / 坏分片超限) 返回 None。
    """
    decoder = json.JSONDecoder()
    rows: list[str] = []
    failures = 0
    pos = 0
    while push := _LIVE_PUSH_RE.search(html, pos):
        try:
            chunk, pos = decoder.raw_decode(html, push.end(1) - 1)
        except (ValueError, RecursionError):
            # 不是合法 JSON 数组 (JS 专有转义 / 嵌套过深): 跳过这个分片
            pos = push.end(1)
            failures += 1
            if failures >= _LIVE_MAX_DECODE_FAILURES:
                return None
            continue
        if isinstance(chunk, list) and len(chunk) > 1 and chunk[0] == 1 and isinstance(chunk[1], str):
            rows.append(chunk[1])

    fallback: dict | None = None
    text = "".join(rows)
    failures = 0
    pos = 0
    while anchor := _LIVE_ROOMINFO_RE.search(text, pos):
        # 捕获组 1 是 roomInfo 的左花括号, 从它起点做括号配平解码 (串内引号/花括号不误伤)
        try:
            room_info, pos = decoder.raw_decode(text, anchor.end(1) - 1)
        except (ValueError, RecursionError):
            pos = anchor.end()
            failures += 1
            if failures >= _LIVE_MAX_DECODE_FAILURES:
                break
            continue
        if room_info:
            if web_rid and room_info.get("web_rid") and str(room_info["web_rid"]) != web_rid:
                continue
            room = room_info.get("room")
            if isinstance(room, dict) and room:
                return room_info
            fallback = fallback or room_info
    return fallback


def _is_room_living(room: dict, now: float) -> bool:
    """直播间是否在播。``now`` 为参考当前时间 (秒), 有服务端时间时优先传服务端时间。"""
    if str(room.get("status")) == _LIVE_STATUS_ENDED:
        return False
    raw = room.get("finish_time")
    try:
        finish_time = 0.0 if raw is None or isinstance(raw, bool) else float(raw)
    except (TypeError, ValueError, OverflowError):  # OverflowError: 超出 float 范围的巨型整数
        finish_time = 0.0
    # 直播中 finish_time 为 0 或紧跟当前时间; 已固定且久远的即刚下播 (status 尚未翻到终态)。
    # 0 / 负数 / NaN / 非数值都视为「没有结束时间」
    if not (math.isfinite(finish_time) and finish_time > 0):
        return True
    return now - finish_time <= _LIVE_FINISH_STALE_SECONDS


@dataclass(slots=True)
class _LiveQuery:
    """reflow/info 一次查询的三态结果: 拿到房间 / 接口明确拒绝 / 没问出结果。"""

    room: dict | None = None
    """接口下发的 ``data.room``; 未下发为 None"""
    server_now: float = 0.0
    """接口 ``extra.now`` (秒); 无为 0"""
    rejected: bool = False
    """接口判定该 id 无效 (业务码 _LIVE_STATUS_INVALID_ID): 不是它认的有效房间 ID"""


def _url_list(block: object) -> list:
    """取 ``{"url_list": [...]}`` 块里的 URL 列表; 结构不符给空列表 (外部 JSON 不保证形态)。"""
    urls = block.get("url_list") if isinstance(block, dict) else None
    return urls if isinstance(urls, list) else []


class DouyinParser(BaseParser):
    platform: ClassVar[Platform] = Platform(name=PlatformEnum.DOUYIN, display_name="抖音")

    def __init__(self):
        super().__init__()
        # 抖音 douyinvod 视频直链 (detail API 的 play_addr) 需 Referer 防盗链校验,
        # 缺失则 403; COMMON_HEADER 全局通用仅含 UA, 在此给本 parser 下载头补上。
        self.headers["Referer"] = "https://www.douyin.com/"

    # https://v.douyin.com/_2ljF4AmKL8
    @handle("v.douyin", r"v\.douyin\.com/[a-zA-Z0-9_\-]+")
    @handle("jx.douyin", r"jx\.douyin\.com/[a-zA-Z0-9_\-]+")
    async def _parse_short_link(self, searched: re.Match[str]):
        url = f"https://{searched.group(0)}"
        return await self.parse_with_redirect(url)

    # https://www.douyin.com/video/7521023890996514083
    # https://www.douyin.com/note/7469411074119322899
    @handle("douyin", r"douyin\.com/(?P<ty>video|note|slides)/(?P<vid>\d+)")
    @handle("iesdouyin", r"iesdouyin\.com/share/(?P<ty>slides|video|note)/(?P<vid>\d+)")
    @handle("m.douyin", r"m\.douyin\.com/share/(?P<ty>slides|video|note)/(?P<vid>\d+)")
    # https://jingxuan.douyin.com/m/video/7574300896016862490?app=yumme&utm_source=copy_link
    @handle("jingxuan.douyin", r"jingxuan\.douyin.com/m/(?P<ty>slides|video|note)/(?P<vid>\d+)")
    async def _parse_douyin(self, searched: re.Match[str]):
        # 三种类型(video/note/slides)统一走 PC detail API:
        #   - slides/note: 只有 detail API 返回 images[].video(实况照片视频),
        #     分享页数据没有该字段;
        #   - video: 自抖音 2026-08 改版, 分享页 _ROUTER_DATA 不再含 videoInfoRes,
        #     旧 parse_video 兜底已死(2026-09-07 统计 7 天 0 成功), 直链只由
        #     detail API 提供。
        # 链接类型仅用于 URL 匹配, 解析行为不再区分。
        return await self.parse_slides(searched.group("vid"))

    # https://webcast.amemv.com/douyin/webcast/reflow/7704962143841422080?u_code=...
    #   (v.douyin.com 直播分享短链重定向落点, 2026-11-06 生产日志确认; 路径数字 = 真实 room_id)
    # https://live.douyin.com/745964462470 (网页端直播间; 数字 = 网页端短号 web_rid,
    #   接口不认, 经房间页换出真实 room_id。抖音号形态 live.douyin.com/<非数字> 暂不支持)
    @handle("webcast.amemv", r"webcast\.amemv\.com/douyin/webcast/reflow/(?P<rid>\d+)")
    @handle("live.douyin", r"live\.douyin\.com/(?P<rid>\d+)")
    async def _parse_live(self, searched: re.Match[str]):
        url = f"https://{searched.group(0)}"
        return await self.parse_live(
            searched.group("rid"), url=url, web_rid=searched.group(0).startswith("live.douyin.com/")
        )

    async def parse_live(self, room_id: str, url: str | None = None, *, web_rid: bool = False) -> ParseResult:
        """解析直播间: 标题 + 主播 + 封面 (无封面时省略) 卡片, 不取直播流。

        ``web_rid`` 为 True 表示 ``room_id`` 是 ``live.douyin.com/<数字>`` 路径里的
        网页端短号 (须先经房间页换成真实 room_id), 否则是 reflow 路径里的真实 room_id。
        判活见 ``_is_room_living``: 不能只看 finish_time (直播中它也非 0), 也不能看
        stream_url (下播房间仍返回带冷存储地址的分辨率表)。
        """
        room, server_now = await self._fetch_live_room(room_id, web_rid=web_rid)

        owner = room.get("owner")
        owner = owner if isinstance(owner, dict) else {}
        cover_urls = _url_list(room.get("cover"))

        title = room.get("title") or "抖音直播间"
        living = _is_room_living(room, server_now or time.time())
        # 观看数: 接口给整数 user_count, 页面只有字符串 user_count_str ("1000+" / "0")
        viewers: object = room.get("user_count")
        if not viewers:
            viewers = str(room.get("user_count_str") or "").strip()
        if living:
            text = "直播中" if viewers in (0, "", "0") else f"直播中 · {viewers} 人观看"
        else:
            text = "已下播"

        avatar_urls = _url_list(owner.get("avatar_thumb"))
        return self.result(
            title=title,
            text=text,
            url=room.get("share_url") or url,
            author=self.create_author(
                owner.get("nickname") or "抖音主播",
                avatar_urls[0] if avatar_urls else None,
            ),
            # 封面仅接口与在播房间页下发: 页面兜底的已下播房间没有封面, 出无封面卡片
            # (标题 + 主播 + 状态) 而不是按失败重试
            contents=[self.create_image_content(cover_urls[0])] if cover_urls else [],
            extra={"content_type": "直播"},
        )

    async def _query_live_room(self, room_id: str, reasons: list[str]) -> _LiveQuery:
        """reflow/info 查房间信息, 结果见 ``_LiveQuery``; 没拿到房间的原因追加到 ``reasons``。"""
        import httpx

        try:
            resp = await self.request(
                _LIVE_INFO_URL, params={**_LIVE_INFO_PARAMS, "room_id": room_id}, headers=self.ios_headers
            )
            payload = resp.json()
        except (ValueError, RecursionError) as e:
            reasons.append(f"接口响应非 JSON ({e!r})")
            return _LiveQuery()
        except (httpx.HTTPError, httpx.InvalidURL) as e:
            reasons.append(f"接口请求失败 ({e!r})")
            return _LiveQuery()
        if not isinstance(payload, dict):
            reasons.append(f"接口响应结构异常 ({type(payload).__name__})")
            return _LiveQuery()
        data = payload.get("data")
        data = data if isinstance(data, dict) else {}
        room = data.get("room")
        if isinstance(room, dict) and room:
            # 房间主体在手就以数据为准, 不再看业务码 (旧实现只在缺房间时才看)
            extra = payload.get("extra")
            now_ms = extra.get("now", 0) if isinstance(extra, dict) else 0
            server_now = float(now_ms) if type(now_ms) in (int, float) and abs(now_ms) < 1e15 else 0.0
            # 实测为毫秒 (13 位); 若是秒 (10 位) 就不再除, 单位猜错会把一切判成在播
            return _LiveQuery(room=room, server_now=server_now / 1000 if server_now > 1e11 else server_now)
        rejected = str(payload.get("status_code")) == _LIVE_STATUS_INVALID_ID
        message = str(data.get("message") or "").strip()
        reasons.append(f"接口未返回房间数据 (status_code={payload.get('status_code')} {message})".rstrip())
        return _LiveQuery(rejected=rejected)

    async def _fetch_live_roominfo_from_page(self, web_rid: str, reasons: list[str]) -> dict | None:
        """抓网页端房间页, 提取内嵌的 ``roomStore.roomInfo``; 拿不到返回 None 并记原因。"""
        import httpx

        try:
            resp = await self.request(
                f"{_LIVE_PAGE_URL}{web_rid}",
                headers={**self.headers, "User-Agent": _PC_WEB_UA, "Referer": _LIVE_PAGE_URL},
                follow_redirects=True,
            )
        except (httpx.HTTPError, httpx.InvalidURL) as e:
            reasons.append(f"房间页请求失败 ({e!r})")
            return None
        room_info = _extract_live_roominfo(resp.text, web_rid)
        if room_info is None:
            # 带上落点: 跟随重定向后落到风控验证页与页面结构变更在失败记录里要能区分
            reasons.append(f"房间页无内嵌房间数据 (status={resp.status_code} url={resp.url} len={len(resp.text)})")
        return room_info

    async def _fetch_live_room(self, room_id: str, *, web_rid: bool = False) -> tuple[dict, float]:
        """取直播间数据 (``data.room`` 形态) 与参考当前时间戳 (秒, 无服务端时间为 0)。

        按入口形态选来源 —— 两种形态路径数字的含义不同 (2026-12-19 实测), 不能混用:

        - reflow 路径 (真实 room_id): 接口直查即得。不去抓房间页: 页面不认真实
          room_id, 一律渲染「未知房间」占位, 接口瞬时故障 (超时/空响应) 若落到这里
          就会被占位页误判成「直播间不存在」, 既不重试也不进 L2 队列。
        - ``live.douyin.com/<数字>`` (网页端短号 web_rid): 接口一律回 10011 (有效与
          无效短号同码, 在这里不构成任何判定), 只能抓房间页 —— 内嵌数据给出真实
          room_id, 再回查接口取完整数据 (已下播房间的封面、整数观看数仅接口下发),
          回查失败 (如该房间被接口以 10033 拒绝) 则直接用页面数据。页面没认这个
          短号 (占位) 或没给出数据时, 兜底再问一次接口 (页面给了 roomId 就用它,
          否则拿路径数字当真实 room_id)。

        「直播间不存在」(TipException, 不重试) 只在来源给出确定性判定时抛出: 接口
        判定 id 无效 (业务码 10011, reflow 形态), 或房间页明确渲染占位 (无 room
        主体、roomId 为空且 web_rid 原样回显) 且接口同样判定无效 (web_rid 形态)。
        其余失败 (接口其他业务码如 10033 forbidden / 超时 / 风控验证页 / 结构变更)
        都是 ParseException (可重试)。
        """
        reasons: list[str] = []
        if not web_rid:
            query = await self._query_live_room(room_id, reasons)
            if query.room is not None:
                return query.room, query.server_now
            if query.rejected:
                raise TipException("直播间不存在或已失效")
            raise ParseException(f"直播间接口未返回房间数据: {'; '.join(reasons)}")

        room_info = await self._fetch_live_roominfo_from_page(room_id, reasons)
        # 空的 room 主体不算数据 (与接口侧「非空才算」一致), 否则会出一张「抖音直播间/直播中」的空卡片
        if room_info is not None and isinstance((room := room_info.get("room")), dict) and room:
            real_id = str(room_info.get("roomId") or room.get("id_str") or "")
            if real_id and real_id != room_id:
                query = await self._query_live_room(real_id, reasons)
                if query.room is not None:
                    return query.room, query.server_now
                logger.info(f"douyin live room {room_id}: 回查真实 room_id 失败, 使用页面数据: {'; '.join(reasons)}")
            # 页面 room 不一定带 owner (已下播房间没有; 主播信息在同级 anchor), 观看数只有
            # user_count_str; 页面数据没有 finish_time, 判活只看 status, 参考时间给 0 即可
            anchor = room_info.get("anchor")
            if not isinstance(room.get("owner"), dict):
                room = {**room, "owner": anchor if isinstance(anchor, dict) else {}}
            return room, 0.0

        # 页面明确渲染了「未知房间」占位: 无 room 主体、roomId 为空, 且 web_rid 原样回显
        # (非空的布局默认态不算 —— 它不是对这个短号的判定)
        placeholder = (
            room_info is not None and not room_info.get("roomId") and str(room_info.get("web_rid") or "") == room_id
        )
        # 兜底再问一次接口: 页面有 roomId 却缺 room 主体就问它, 否则拿路径数字当真实 room_id
        query = await self._query_live_room(str((room_info or {}).get("roomId") or room_id), reasons)
        if query.room is not None:
            return query.room, query.server_now
        if query.rejected and placeholder:
            logger.info(f"douyin live room {room_id}: 房间页渲染未知房间占位, 接口亦判定无效: {'; '.join(reasons)}")
            raise TipException("直播间不存在或已失效")
        if room_info is not None and not placeholder:
            reasons.append(f"房间页数据缺 room 主体 (roomId={room_info.get('roomId')!r})")
        raise ParseException(f"直播间未返回房间数据: {'; '.join(reasons)}")

    async def _request_detail(self, video_id: str, forms: tuple[str, ...] | None = None):
        """依次以五种形态请求 detail 接口: open-api -> app-api -> 签名 -> websign -> Bytespider。

        forms 限定只走给定形态 (按上一轮过滤结论定向重试用, 如 story 过滤后
        仅试 app-api), None 走全链。

        - open-api (主力): 极简参数 {aweme_id, aid, version_code} + Origin/Referer
          指向 open.douyin.com, 该入口不校验 a_bogus 签名与登录态, 2026-09 实测
          最稳 (上游 fllesser #584 同款形态);
        - app-api: 安卓 App 端点 (aweme.snssdk.com) 免签名免 Cookie 直连, 设备
          参数由 parser_douyin_app_device_profile 配置注入 (背景见 appapi 模块
          文档)。与 web 端不同 host/风控域, 排在签名形态之前——open-api 失败
          多为 web 端 IP 级风控, 同 host 的签名链一并受限, 切 host 比换签名形
          态更有效; 未配置设备参数时跳过;
        - 签名: 完整 PC web 参数 + a_bogus 签名, 配置了 ttwid/cookie 时附凭据,
          对无签名形态整体被封的场景兜底;
        - websign (配置 uifid 才启用): 签名形态之上追加 secsdk 网页签名
          x-secsdk-web-signature + uifid (query 与三同名 header), 与官方页面
          请求形态一致;
        - Bytespider (最后保险): 爬虫 UA 免签名, 字节加反查校验即失效。

        Returns:
            最后一次成功发出的响应(可能为空 body), 每种形态都请求异常时为 None。
            空 body / None 由调用方统一转 ParseException。
        """
        import httpx

        from . import ttwid as dy_ttwid
        from ...config import pconfig

        # 元素为 (形态名, headers, url, params): params 为 dict 时交给 httpx
        # 编码; 为 None 时 url 已含完整 query (websign 形态, 预映像须与发送
        # 字节一致, 编码由 websign 全权负责)
        variants: list[tuple[str, dict[str, str], str, dict[str, str] | None]] = []

        # 1. open-api 形态 (主力)。version_code 不可省: 缺了服务端按过旧客户端
        # 处理, 把 desc 截断并追加「……版本过低，升级后可展示全部信息」(2026-10-17
        # 实测 7697490232783271763, 仅补该参数即恢复完整文案)。
        variants.append(
            (
                "open-api",
                {
                    **self.headers,
                    "Origin": "https://open.douyin.com",
                    "Referer": "https://open.douyin.com/",
                },
                _DETAIL_URL,
                {"aweme_id": video_id, "aid": "6383", "version_code": _VERSION_CODE},
            )
        )

        # 1b. app-api 形态: 安卓 App 端点免签名直连, 配置了设备参数才启用
        if app_profile := appapi.parse_profile(pconfig.douyin_app_device_profile):
            app_headers, app_params = appapi.build_request(app_profile, video_id)
            variants.append(("app-api", app_headers, appapi.DETAIL_URL, app_params))

        # 2. 签名形态: PC web UA + X-Requested-With 缺一不可, 否则风控返回
        # 200 + 空 body; 组装完整参数后追加 msToken(仿浏览器随机占位) 与
        # a_bogus 签名(必须最后追加)。配置了 ttwid/cookie 时附上, 抗风控能力
        # 显著更强 (凭据获取见 ttwid.get_effective_credential)。
        signed_headers = {
            **self.headers,
            "User-Agent": _PC_WEB_UA,
            "Referer": "https://www.douyin.com/",
            "X-Requested-With": "XMLHttpRequest",
        }
        if credential := dy_ttwid.get_effective_credential():
            signed_headers["Cookie"] = credential
        signed_params: dict[str, str] = {
            **_PC_WEB_COMMON_PARAMS,
            "aweme_id": video_id,
            "msToken": secrets.token_hex(64),
        }
        # a_bogus 存**未编码**原文, 由 httpx 统一编码一次 (浏览器线上即单一
        # 编码)。旧实现先 quote 再入 dict, httpx 会把 % 再编成 %25 (双重编码),
        # 服务端解码一次得不到签名原文——签名形态间歇性空 body 的诱因之一。
        signed_params["a_bogus"] = _ABOGUS.get_value(signed_params)
        variants.append(("signed", signed_headers, _DETAIL_URL, signed_params))

        # 2b. websign 增强形态 (配置了 uifid 才启用; uifid 三级来源见
        # ttwid.get_effective_uifid)。签名覆盖 query 全部字节 (含 a_bogus)，
        # 故 query 由 websign 按secsdk 的 URLSearchParams 规则编码生成后
        # 拼成完整 URL 原样发送, 不再走 httpx params。
        if uifid := dy_ttwid.get_effective_uifid():
            query, _signature, sig_headers = websign.sign(signed_params, uifid)
            variants.append(("websign", {**signed_headers, **sig_headers}, f"{_DETAIL_URL}?{query}", None))

        # 3. Bytespider 爬虫 UA (最后保险)
        variants.append(
            (
                "bytespider",
                {"User-Agent": _BYTE_SPIDER_UA},
                _DETAIL_URL,
                {
                    "aweme_id": video_id,
                    "aid": "6383",
                    "version_code": _VERSION_CODE,
                    "device_platform": "webapp",
                },
            )
        )

        response = None
        for name, form_headers, url, params in variants:
            if forms is not None and name not in forms:
                continue
            try:
                response = await self.request(url, headers=form_headers, params=params)
            except httpx.HTTPError as e:
                # 403 风控/限流/超时都归入此分支, 换下一形态重试
                logger.warning(f"douyin detail API ({name}) failed for {video_id}: {e!r}")
                continue
            if response.content:
                logger.debug(f"douyin detail API ({name}) succeeded for {video_id}")
                break
        return response

    async def _parse_story_via_service(self, video_id: str):
        """「故事」内容经模拟器采集服务解析, 服务未配置/失败返回 None。

        服务契约: GET {service}/story?id={aweme_id}[&token=...] →
        ``{"ok": true, "images": [签名直链...], "avatars": [url],
        "desc": str, "nickname": str}``; 图片为 14 天有效的 douyinpic
        签名直链 (App 渠道采集, 见记忆 douyin-mumu-frida-pipeline)。
        """
        from ...config import pconfig

        service = pconfig.douyin_story_service
        if not service:
            return None
        params: dict[str, str] = {"id": video_id}
        if token := pconfig.douyin_story_token:
            params["token"] = token
        data = await _request_story_service(service, params)
        if not data or not data.get("ok"):
            logger.warning(f"douyin story service no result for {video_id}: {str(data)[:200]}")
            return None
        raw_images = data.get("images") or []
        images = [u for u in raw_images if isinstance(u, str) and u.startswith("http")]
        if not images:
            return None
        avatars = data.get("avatars") or []
        # 空列表必须一起判: `avatars[0]` 在 `avatars == []` 时直接 IndexError,
        # 会把整条故事解析打挂并被上层重试 3 次 (服务侧对无头像作品返回空数组)
        avatar = avatars[0] if isinstance(avatars, list) and avatars and isinstance(avatars[0], str) else None
        nickname = data.get("nickname")
        author = self.create_author(
            nickname if isinstance(nickname, str) and nickname else "抖音用户",
            avatar,
        )
        desc = data.get("desc")
        return self.result(
            title=desc if isinstance(desc, str) and desc else "抖音「故事」",
            author=author,
            contents=self.create_image_contents(images),
            # 采集时刻近似发布时间 (服务侧无 create_time, 卡片仅显示日期)
            timestamp=int(time.time()),
        )

    async def _parse_story_via_app(self, video_id: str):
        """story 渠道过滤后走 App 端点直连重试, 未配置设备参数/拿不到数据返回 None。

        App 端点是 story 渠道内容的原生分发渠道: web 端被 story_25_filter
        拒发的作品, App 直连通常仍下发完整 detail (2026-10-10 实测
        7694643968583141755「租房李老师」: open-api 返回 story_25_filter,
        App 直连返回全量含播放直链)。变体链对 open-api 的**非空过滤响应**
        会即停 (无法在链内区分数据与过滤体), 故在此定向补试。
        """
        from . import slides
        from ...config import pconfig

        if appapi.parse_profile(pconfig.douyin_app_device_profile) is None:
            return None
        response = await self._request_detail(video_id, forms=("app-api",))
        if response is None or not response.content:
            logger.warning(f"douyin app endpoint no data for story-filtered {video_id}")
            return None
        try:
            aweme_detail = slides.decode_aweme_detail(response.content)
        except Exception as e:
            logger.warning(f"douyin app endpoint decode failed for {video_id}: {e!r}")
            return None
        if aweme_detail is None or aweme_detail.is_deleted:
            logger.warning(f"douyin app endpoint still filtered/unavailable for {video_id}")
            return None
        return await self._build_slides_result(aweme_detail, video_id)

    async def parse_slides(self, video_id: str):
        from . import slides

        response = await self._request_detail(video_id)
        if response is None or not response.content:
            raise ParseException(
                f"douyin detail API unavailable for {video_id} "
                "after open-api/app-api/signed/websign/bytespider attempts (likely risk-controlled)"
            )

        try:
            aweme_detail = slides.decode_aweme_detail(response.content)
        except Exception as e:
            # 已删作品的 detail 可能缺 author/desc 等必填字段导致两格式都
            # ValidationError, 落入此分支; 响应里若带删除证据仍给准确提示
            if slides.is_deleted_response(response.content):
                raise TipException("该抖音作品已被删除，无法解析") from e
            # decode 失败可能是字段结构变更或返回了非 JSON 错误页
            preview = response.content[:200]
            logger.warning(
                f"decode douyin detail failed for {video_id}: {e!r} len={len(response.content)} preview={preview!r}"
            )
            raise ParseException(f"decode douyin detail failed for {video_id}: {e}") from e
        if aweme_detail is None:
            # 删除判定优先于渠道过滤: 服务端明确删除证据 (deleted 形态的
            # filter_reason / 中英文"已删除"提示语) 是确定性失败, 先给出
            # 准确提示 (判定规则见 slides.is_deleted_response)
            if slides.is_deleted_response(response.content):
                raise TipException("该抖音作品已被删除，无法解析")
            # 内容级过滤 (如 story_25_filter): 服务端对 web 端明确不下发数据,
            # 属确定性失败 → TipException 不盲目重试 (parse_retry 对
            # TipException 不重试, matchers 发提示消息)
            if reason := slides.extract_filter_reason(response.content):
                if reason.startswith("story"):
                    # story 渠道是 App 原生渠道: 先试 App 端点直连 (配置了设备
                    # 参数才有), 拿不到再落模拟器采集服务, 最后提示
                    if (app_result := await self._parse_story_via_app(video_id)) is not None:
                        return app_result
                    if (story_result := await self._parse_story_via_service(video_id)) is not None:
                        return story_result
                    raise TipException("该内容是抖音「故事」，仅在抖音 App 内可见，无法解析")
                # 权限类过滤 (好友可见/私密) 是服务端权限判定, 全渠道无解, 给
                # 固定文案; 未收录的 reason 落服务端自带 detail_msg, 再退回
                # 通用 reason 提示 (2026-12-24 status_friend_see 实测)。
                # detail_msg 兜底仅在 filter_reason 存在时可达: 无 reason 的
                # 未知响应形态落 ParseException 走重试, 比直接提示更稳
                if tip := slides.PERMISSION_FILTER_TIPS.get(reason):
                    raise TipException(tip)
                if msg := slides.extract_filter_detail_msg(response.content):
                    raise TipException(f"抖音提示：{msg}，无法解析该作品")
                raise TipException(f"抖音未向网页端开放该内容（{reason}），无法解析")
            raise ParseException(f"can't find aweme_detail in PC detail API: {video_id}")

        # 已删作品的另一种形态: detail 仍完整下发但 status.is_delete 置位
        # (媒体直链通常随之失效), 在构建内容前拦截
        if aweme_detail.is_deleted:
            raise TipException("该抖音作品已被删除，无法解析")

        return await self._build_slides_result(aweme_detail, video_id)

    async def _build_slides_result(self, aweme_detail, video_id: str):
        """由解码后的 aweme_detail 构建 ParseResult (幻灯片合并/图文/实况/视频)。"""
        from ...utils import ffmpeg_available
        from ...config import pconfig
        from ...douyin_slides_switch import current_slides_legacy_mode

        contents = []

        # bgm_url 是随机 choice 的, 只取一次: 幻灯片与实况分支共用同一条 URL,
        # 同一 BGM 走同一缓存文件, 不重复下载
        bgm_url = aweme_detail.bgm_url

        # 群级「逐项发送」开关 (<前缀>抖音图文开启): 本群不合成幻灯片, 回到
        # 图片合并转发 + BGM 音频的旧形态; 默认 (未开启/私聊/无消息上下文) 合成
        legacy_mode = await current_slides_legacy_mode()

        if (
            (media_items := aweme_detail.media_items)
            and bgm_url
            and pconfig.douyin_note_slideshow
            and ffmpeg_available()
            and not legacy_mode
        ):
            # 图文(含实况照片混排)在 App 内是随 BGM 轮播的**单条**视频: 静态图
            # 按目标时长快切、实况照片按自身时长原速播放, 循环到 BGM 结束, 统一
            # 合成一条发送; 否则幻灯片 + 每条实况各发一视频 (线上 4ueJKZQ0tpI
            # 实测发了两条)。纯实况帖同样合成为一条。cache_key 带 v4: 合并语义
            # 变化后换 key, 已缓存旧产物自然过期。开关关闭或 ffmpeg 不可用时
            # 回退逐项发送(旧行为)。纯视频帖 media_items 为空, 不进此分支。
            cover_url = None
            if not any(kind == "image" for kind, _ in media_items):
                covers = aweme_detail.dynamic_cover_urls
                cover_url = covers[0] if covers else None

            def _slides_fallback() -> list[ImageContent | DynamicContent]:
                # 合成失败/超时时的降级出口: 回退逐项直发(旧行为)。惰性构建——
                # 仅降级时才创建下载任务, 合成成功则零开销
                items: list[ImageContent | DynamicContent] = []
                if image_urls := aweme_detail.image_urls:
                    items.extend(self.create_image_contents(image_urls))
                if dynamic_urls := aweme_detail.dynamic_urls:
                    items.extend(
                        self.create_dynamic_contents(
                            dynamic_urls,
                            cover_urls=aweme_detail.dynamic_cover_urls,
                            bgm_url=bgm_url,
                        )
                    )
                return items

            contents.append(
                self.create_slideshow_content(
                    media_items,
                    bgm_url,
                    cache_key=f"douyin-slideshow-v4-{video_id}",
                    cover_url=cover_url,
                    fallback=_slides_fallback,
                )
            )
        else:
            # 添加图片内容 (纯静态图)
            if image_urls := aweme_detail.image_urls:
                contents.extend(self.create_image_contents(image_urls))

            # 添加动态内容 (实况照片对应的 mp4 视频)
            if dynamic_urls := aweme_detail.dynamic_urls:
                contents.extend(
                    self.create_dynamic_contents(
                        dynamic_urls,
                        cover_urls=aweme_detail.dynamic_cover_urls,
                        bgm_url=bgm_url,
                    )
                )
            elif legacy_mode and media_items and bgm_url:
                # 逐项发送模式下纯静态图文补发一条 BGM 音频 (图片由渲染层合并
                # 转发)。带实况的帖子 BGM 已并入实况视频, 不再重复发; 全局开关
                # 关闭 / ffmpeg 缺失的降级路径维持原行为不补; 纯视频帖
                # media_items 为空, 不进此分支。
                contents.append(self.create_audio_content(bgm_url))

        # 普通视频 (images/dynamic 均空, 顶层 video 含 play_addr)
        # 自抖音 2026-08 改版, 普通视频改由 detail API 提供直链。
        # `if not contents` 确保仅纯视频进此分支, 图文/实况不受影响。
        if not contents and (video_url := aweme_detail.video_url):
            contents.append(self.create_video_content(video_url, aweme_detail.cover_url, aweme_detail.duration_seconds))

        # 构建作者
        author = self.create_author(aweme_detail.name, aweme_detail.avatar_url)

        return self.result(
            title=aweme_detail.desc,
            author=author,
            contents=contents,
            # SlidesData 是秒, PictureSlidesData 是毫秒, 用统一 property 兜齐
            timestamp=aweme_detail.create_time_seconds,
        )
