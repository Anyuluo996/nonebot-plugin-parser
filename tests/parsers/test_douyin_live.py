"""抖音直播链接解析测试（封面卡片形态，不取直播流）。

线上案例 (2026-11-06)：群友发直播分享短链 v.douyin.com/REDACTED，
重定向落点 webcast.amemv.com/douyin/webcast/reflow/<room_id> 旧版无对应
模式，跨 parser 路由也无人接 → ParseException 无法匹配，即时重试 4 次 +
L2 三轮全灭。接口 reflow/info 匿名直连可用（同日 线上 容器网络栈实测）。

线上案例 (2026-12-19)：live.douyin.com/<web_rid> 形态自 11-06 上线起从未成功——
路径数字是网页端短号 web_rid 而非真实 room_id，reflow/info 一律回 10011
Request params error（有效短号与无效短号同码），旧实现把业务码非 0 一律当
「直播间不存在或已失效」发给用户。修复：按入口形态选来源——reflow 形态只走
接口；web_rid 形态抓房间页内嵌数据换出真实 room_id 再回查接口。同日实测直播中
房间 finish_time 并非 0 而是跟随服务端时间滚动，只看它会把在播误报成「已下播」；
个别已下播房间被接口以 10033 forbidden 拒绝，不是「不存在」。
"""

import re
import json
import asyncio
from pathlib import Path

import httpx
import pytest

# 线上真实落点（该房间 2026-11-06 已下播，reflow/info 仍返回房间信息+封面）
ROOM_ID = "7704962143841422080"
REFLOW_API = "https://webcast.amemv.com/webcast/room/reflow/info/"
REFLOW_URL = f"https://webcast.amemv.com/douyin/webcast/reflow/{ROOM_ID}?u_code=REDACTED&did=REDACTED"
# 网页端数字短号形态 (web_rid, 非真实 room_id); WEB_ROOM_ID 是该短号对应的真实房间 ID
WEB_RID = "745964462470"
WEB_ROOM_ID = "7376083140344859455"
LIVE_PAGE = "https://live.douyin.com/"
LIVE_WEB_URL = f"{LIVE_PAGE}{WEB_RID}"

# 接口 extra.now (毫秒) 对应的服务端时间 (秒)
SERVER_NOW = 1_797_621_173
# 与实现常量 _LIVE_FINISH_STALE_SECONDS 一致
STALE_WINDOW = 600
COVER = "https://p3-webcast.douyinpic.com/webcast-cover/7708824897815841590~tplv.image"
AVATAR = "https://p3.douyinpic.com/aweme/100x100/aweme-avatar/tos-cn-i-0813c001_oQ.jpeg"
OWNER = {"nickname": "一只鱼笨笨", "avatar_thumb": {"url_list": [AVATAR]}}


def _share_url(room_id: str) -> str:
    return f"https://webcast.amemv.com/douyin/webcast/reflow/{room_id}?u_code=REDACTED"


def _api_payload(id_str: str = ROOM_ID, **room) -> dict:
    """reflow/info 成功响应; 默认是在播房间 (status=2, finish_time 为 0 的旧认知形态)。"""
    base = {
        "id_str": id_str,
        "title": "一只鱼笨笨正在直播",
        "status": 2,
        "user_count": 12,
        "finish_time": 0,
        "share_url": _share_url(id_str),
        "cover": {"url_list": [COVER]},
        "owner": OWNER,
    }
    return {"status_code": 0, "data": {"room": {**base, **room}}, "extra": {"now": SERVER_NOW * 1000}}


# 无效 ID (不存在的房间号 / 短号 / 缺参) 一律 10011: 有效 web_rid 与无效短号同码,
# 所以业务码非 0 不能一概当「房间不存在」
_PARAMS_ERROR = {
    "data": {"message": "Request params error", "prompts": "Request params error\t"},
    "extra": {"now": SERVER_NOW * 1000},
    "status_code": 10011,
}

# 个别已下播房间被接口拒绝访问: 提示是 "Server upgrading. Please try again.",
# 不是无效 ID —— 房间页仍有它的标题/主播/状态
_FORBIDDEN = {
    "data": {"message": "forbidden", "prompts": "Server upgrading. Please try again."},
    "extra": {"now": SERVER_NOW * 1000},
    "status_code": 10033,
}

# 房间页内嵌的 roomStore.roomInfo (在播房间): roomId 即真实 room_id; room 是精简主体,
# 主播信息在同级 anchor, 观看数只有 user_count_str
_PAGE_ROOMINFO_LIVING = {
    "roomId": WEB_ROOM_ID,
    "web_rid": WEB_RID,
    "anchor": {"nickname": "一只鱼笨笨", "avatar_thumb": {"url_list": [AVATAR]}, "sec_uid": "MS4wLjABAAAA"},
    "room": {
        "id_str": WEB_ROOM_ID,
        "status": 2,
        "status_str": "2",
        "title": "一只鱼笨笨正在直播",
        "user_count_str": "1000+",
        "cover": {"url_list": [COVER]},
    },
    "web_stream_url": {"flv_pull_url": {}},
}

# 已下播房间的页面数据: 没有 cover / owner / stream_url
_PAGE_ROOMINFO_ENDED = {
    "roomId": WEB_ROOM_ID,
    "web_rid": WEB_RID,
    "anchor": {"nickname": "一只鱼笨笨", "avatar_thumb": {"url_list": [AVATAR]}, "sec_uid": "MS4wLjABAAAA"},
    "room": {
        "id_str": WEB_ROOM_ID,
        "status": 4,
        "status_str": "4",
        "title": "一只鱼笨笨正在直播",
        "user_count_str": "0",
    },
    "web_stream_url": None,
}

# 未知房间: 页面照常 200, 但只渲染占位 (无 room 主体、roomId 为空, web_rid 原样回显)
_PAGE_ROOMINFO_PLACEHOLDER = {
    "roomId": "",
    "web_rid": WEB_RID,
    "anchor": {"nickname": WEB_RID, "avatar_thumb": {"url_list": []}, "sec_uid": ""},
    "web_stream_url": None,
}


def _script(body: str) -> str:
    return f"<script>{body}</script>"


def _pace_push(row_text: str, *, terminator: str = "") -> str:
    """构造一行流式分片 script: 行文本作为 JSON 字符串字面量嵌在数组参数里 (与线上一致)。"""
    return _script(f"self.__pace_f.push({json.dumps([1, row_text], ensure_ascii=False)}){terminator}")


def _route_row(room_info: dict) -> str:
    """承载房间数据的路由分片行文本 (行内是内嵌 JSON)。"""
    store = json.dumps({"roomInfo": room_info, "emojiList": [], "linkmicStore": {}}, ensure_ascii=False)
    return 'd:["$","$L12",null,{"state":{"roomStore":' + store + "}}]"


def _page_html(room_info: dict | None, layout_roominfo: dict | None = None) -> str:
    """还原线上页面结构: 先是布局默认态的 roomStore (roomInfo 为空对象), 真实数据在靠后的路由分片。

    ``room_info`` 为 None 时不输出路由分片 (只有布局默认态的壳页)。
    """
    layout_store = json.dumps({"roomInfo": layout_roominfo if layout_roominfo is not None else {}})
    layout = '2:["$","$L3",null,{"state":{"appStore":{},"roomStore":' + layout_store + "}}]"
    manifest = '1:I{"id":"36197","chunks":["7664"]}'
    route = _pace_push(_route_row(room_info)) if room_info is not None else ""
    return (
        "<html><head><title>抖音直播</title></head><body><div id='root'></div>"
        f"{_script('self.__pace_f.push([0])')}{_pace_push(manifest)}{_pace_push(layout)}"
        f"{route}{_script('self.__pace_f.push([3])')}</body></html>"
    )


class _FakeResp:
    def __init__(self, payload: object, url: str):
        self._payload = payload
        self.url = url
        self.status_code = 200
        self.text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)

    def json(self) -> object:
        if isinstance(self._payload, str):
            raise ValueError("non-json response")
        return self._payload


class _FakeClient:
    """``parser.request`` 替身: 按 URL 前缀匹配路由, 一条路由只应答一次请求 (不约束顺序,
    请求顺序靠 ``trail()`` 断言钉住); 记录每次调用的 (url, kwargs)。"""

    def __init__(self, *routes: tuple[str, object]):
        self.routes = list(routes)
        self.calls: list[tuple[str, dict]] = []

    async def __call__(self, url: str, **kwargs):
        self.calls.append((url, kwargs))
        for index, (prefix, payload) in enumerate(self.routes):
            if url.startswith(prefix):
                self.routes.pop(index)
                if isinstance(payload, Exception):
                    raise payload
                return _FakeResp(payload, url)
        raise AssertionError(f"unexpected request: {url}")

    def trail(self) -> list[tuple[str, str | None]]:
        """请求轨迹: 接口记 (URL, 所查 room_id), 其余记 (完整 URL, None)。"""
        return [
            (url, (kwargs.get("params") or {}).get("room_id")) if url == REFLOW_API else (url, None)
            for url, kwargs in self.calls
        ]


@pytest.fixture
def fake_img_download(monkeypatch):
    """封面不真下载: download_img 被 @auto_task 包装为调用即返回 Task, 这里保持同形态。"""
    from nonebot_plugin_parser.parsers import base as parser_base

    def _fake_download_img(_url, **_kwargs):
        return asyncio.ensure_future(asyncio.sleep(0, result=Path("/tmp") / "fake_img.jpg"))

    monkeypatch.setattr(parser_base.DOWNLOADER, "download_img", _fake_download_img)


def test_search_url_matches_live_links():
    """webcast reflow 落点与 live.douyin.com 数字房间号都应被抖音 parser 匹配。"""
    from nonebot_plugin_parser.parsers import DouyinParser

    parser = DouyinParser()

    keyword, searched = parser.search_url(REFLOW_URL)
    assert keyword == "webcast.amemv"
    assert searched.group("rid") == ROOM_ID

    keyword, searched = parser.search_url(LIVE_WEB_URL)
    assert keyword == "live.douyin"
    assert searched.group("rid") == WEB_RID


# reflow 形态下接口的各类「没问出结果」: 传输层失败 / 空响应 / 结构异常 / 拒绝访问 —— 都不是「ID 无效」
_API_FAILURES = [
    pytest.param(httpx.ReadTimeout("timed out"), id="read-timeout"),
    pytest.param(httpx.ConnectError("refused"), id="connect-error"),
    pytest.param(
        httpx.HTTPStatusError(
            "Server Error '503'", request=httpx.Request("GET", REFLOW_API), response=httpx.Response(503)
        ),
        id="http-503",
    ),
    pytest.param("", id="empty-body"),
    pytest.param({"status_code": 0, "data": {}}, id="no-room-key"),
    pytest.param({"status_code": 0, "data": {"room": "not-a-dict"}}, id="room-not-dict"),
    pytest.param({"status_code": 0, "data": {"room": {}}}, id="empty-room"),
    pytest.param([], id="non-dict-payload"),
    pytest.param(_FORBIDDEN, id="forbidden-10033"),
]


@pytest.mark.parametrize(
    ("room", "expect_text"),
    [
        pytest.param({"status": 2, "finish_time": 0}, "直播中 · 12 人观看", id="living"),
        # 2026-12-19 实测: 在播房间 finish_time 跟随服务端时间滚动 (≈now-20s), 并非 0
        pytest.param({"status": 2, "finish_time": SERVER_NOW - 20}, "直播中 · 12 人观看", id="living-rolling-finish"),
        # 刚下播: status 尚未翻到终态仍是 2, finish_time 已固定 (2026-11-06 线上形态)
        pytest.param({"status": 2, "finish_time": SERVER_NOW - 3600}, "已下播", id="ended-stale-finish"),
        # 下播终态: 仍返回带冷存储地址的 stream_url 分辨率表 (不可用于判活), user_count 归零
        pytest.param(
            {
                "status": 4,
                "finish_time": SERVER_NOW - 90000,
                "user_count": 0,
                "stream_url": {"flv_pull_url": {"FULL_HD1": "http://pull-cold-f5.douyincdn.com/x_uhd.flv"}},
            },
            "已下播",
            id="ended-status",
        ),
    ],
)
@pytest.mark.asyncio
async def test_parse_live_cover_only(monkeypatch, fake_img_download, room, expect_text):
    """reflow/info 房间数据 → 封面图片 + 标题/主播/状态文案，不产生视频内容。"""
    from nonebot_plugin_parser.parsers import DouyinParser

    parser = DouyinParser()
    client = _FakeClient((REFLOW_API, _api_payload(**room)))
    monkeypatch.setattr(parser, "request", client)

    keyword, searched = parser.search_url(REFLOW_URL)
    result = await parser.parse(keyword, searched)

    assert client.trail() == [(REFLOW_API, ROOM_ID)], "reflow 形态只查一次接口, 不抓页面"
    assert result.title == "一只鱼笨笨正在直播"
    assert result.author is not None, "作者信息缺失"
    assert result.author.name == "一只鱼笨笨"
    assert result.img_contents, "封面图片缺失"
    assert not result.video_contents, "直播解析不应产生视频内容"
    assert result.text == expect_text
    assert result.url == _share_url(ROOM_ID)


@pytest.mark.asyncio
async def test_parse_live_reflow_accepts_string_typed_fields(monkeypatch, fake_img_download):
    """接口的数字字段有字符串形态 (status/finish_time/user_count), 判活与文案不受影响。"""
    from nonebot_plugin_parser.parsers import DouyinParser

    parser = DouyinParser()
    payload = _api_payload(status="4", finish_time=str(SERVER_NOW - 3600), user_count="0")
    monkeypatch.setattr(parser, "request", _FakeClient((REFLOW_API, payload)))

    keyword, searched = parser.search_url(REFLOW_URL)
    result = await parser.parse(keyword, searched)

    assert result.text == "已下播"


@pytest.mark.asyncio
async def test_parse_live_reflow_room_wins_over_business_code(monkeypatch, fake_img_download):
    """响应里带了房间主体就以数据为准, 不因业务码非 0 误报「不存在」。"""
    from nonebot_plugin_parser.parsers import DouyinParser

    parser = DouyinParser()
    payload = {**_api_payload(), "status_code": 10086}
    monkeypatch.setattr(parser, "request", _FakeClient((REFLOW_API, payload)))

    keyword, searched = parser.search_url(REFLOW_URL)
    result = await parser.parse(keyword, searched)

    assert result.title == "一只鱼笨笨正在直播"
    assert result.img_contents, "封面图片缺失"


@pytest.mark.asyncio
async def test_parse_live_living_uses_server_time_not_local_clock(monkeypatch, fake_img_download):
    """判活的时间基准是接口 extra.now: 本机时钟跑偏也不把在播误判成已下播。"""
    import nonebot_plugin_parser.parsers.douyin as dy_module
    from nonebot_plugin_parser.parsers import DouyinParser

    monkeypatch.setattr(dy_module.time, "time", lambda: SERVER_NOW + 10**7)
    parser = DouyinParser()
    monkeypatch.setattr(parser, "request", _FakeClient((REFLOW_API, _api_payload(finish_time=SERVER_NOW - 20))))

    keyword, searched = parser.search_url(REFLOW_URL)
    result = await parser.parse(keyword, searched)

    assert result.text == "直播中 · 12 人观看"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("room", "images"),
    [
        pytest.param({"cover": None}, 0, id="no-cover"),
        pytest.param({"cover": "garbage"}, 0, id="cover-not-a-dict"),
        pytest.param({"cover": {"url_list": "not-a-list"}}, 0, id="url-list-not-a-list"),
        pytest.param({"owner": {**OWNER, "avatar_thumb": "garbage"}}, 1, id="avatar-not-a-dict"),
    ],
)
async def test_parse_live_malformed_media_blocks_do_not_crash(monkeypatch, fake_img_download, room, images):
    """封面/头像块结构不符时不炸: 有封面出封面, 没封面出无封面卡片 (标题 + 主播 + 状态)。"""
    from nonebot_plugin_parser.parsers import DouyinParser

    parser = DouyinParser()
    monkeypatch.setattr(parser, "request", _FakeClient((REFLOW_API, _api_payload(**room))))

    keyword, searched = parser.search_url(REFLOW_URL)
    result = await parser.parse(keyword, searched)

    assert result.title == "一只鱼笨笨正在直播"
    assert result.text == "直播中 · 12 人观看"
    assert result.author is not None
    assert result.author.name == "一只鱼笨笨"
    assert len(result.img_contents) == images


@pytest.mark.asyncio
async def test_parse_live_web_rid_resolved_via_page(monkeypatch, fake_img_download):
    """live.douyin.com/<web_rid>: 接口不认短号 → 房间页换出真实 room_id → 回查接口取完整数据。"""
    from nonebot_plugin_parser.parsers import DouyinParser
    from nonebot_plugin_parser.parsers.douyin import _PC_WEB_UA, _LIVE_PAGE_URL

    parser = DouyinParser()
    client = _FakeClient(
        (LIVE_PAGE, _page_html(_PAGE_ROOMINFO_LIVING)),
        (REFLOW_API, _api_payload(WEB_ROOM_ID, status=4, user_count=0, finish_time=SERVER_NOW - 3600)),
    )
    monkeypatch.setattr(parser, "request", client)

    keyword, searched = parser.search_url(LIVE_WEB_URL)
    result = await parser.parse(keyword, searched)

    assert client.trail() == [(LIVE_WEB_URL, None), (REFLOW_API, WEB_ROOM_ID)], "页面 URL 带短号; 不拿短号去查接口"
    page_kwargs = client.calls[0][1]
    assert page_kwargs["follow_redirects"] is True
    assert page_kwargs["headers"]["User-Agent"] == _PC_WEB_UA
    assert page_kwargs["headers"]["Referer"] == _LIVE_PAGE_URL
    assert result.title == "一只鱼笨笨正在直播"
    assert result.text == "已下播", "以接口完整数据的终态为准, 而非页面上的在播快照"
    assert result.author is not None
    assert result.author.name == "一只鱼笨笨"
    assert result.img_contents, "封面缺失"
    assert result.url == _share_url(WEB_ROOM_ID), "接口给了 share_url (规范分享链) 时优先用"


@pytest.mark.asyncio
async def test_parse_live_web_rid_uses_page_data_when_requery_fails(monkeypatch, fake_img_download):
    """回查接口失败时不前功尽弃: 直接用页面数据 (主播取同级 anchor, 观看数取 user_count_str)。"""
    from nonebot_plugin_parser.parsers import DouyinParser

    parser = DouyinParser()
    client = _FakeClient(
        (LIVE_PAGE, _page_html(_PAGE_ROOMINFO_LIVING)),
        (REFLOW_API, httpx.ConnectError("boom")),
    )
    monkeypatch.setattr(parser, "request", client)

    keyword, searched = parser.search_url(LIVE_WEB_URL)
    result = await parser.parse(keyword, searched)

    assert result.text == "直播中 · 1000+ 人观看"
    assert result.author is not None
    assert result.author.name == "一只鱼笨笨"
    assert result.img_contents, "封面缺失"
    assert result.url == LIVE_WEB_URL, "页面数据无 share_url, 回落入口链接"


@pytest.mark.asyncio
async def test_parse_live_web_rid_forbidden_room_falls_back_to_page(monkeypatch, fake_img_download):
    """已下播房间被接口 10033 拒绝: 用页面数据出无封面卡片, 不报「不存在」也不按失败重试。"""
    from nonebot_plugin_parser.parsers import DouyinParser

    parser = DouyinParser()
    client = _FakeClient((LIVE_PAGE, _page_html(_PAGE_ROOMINFO_ENDED)), (REFLOW_API, _FORBIDDEN))
    monkeypatch.setattr(parser, "request", client)

    keyword, searched = parser.search_url(LIVE_WEB_URL)
    result = await parser.parse(keyword, searched)

    assert client.trail() == [(LIVE_WEB_URL, None), (REFLOW_API, WEB_ROOM_ID)]
    assert result.title == "一只鱼笨笨正在直播"
    assert result.text == "已下播"
    assert result.author is not None
    assert result.author.name == "一只鱼笨笨"
    assert result.img_contents == [], "已下播房间的页面数据没有封面"


@pytest.mark.asyncio
async def test_parse_live_web_rid_page_data_tolerates_odd_fields(monkeypatch, fake_img_download):
    """页面数据兜底: 观看数 "0" 不显示成「0 人观看」, anchor 不是对象也不炸。"""
    from nonebot_plugin_parser.parsers import DouyinParser

    room_info = {
        **_PAGE_ROOMINFO_LIVING,
        "anchor": "garbage",
        "room": {**_PAGE_ROOMINFO_LIVING["room"], "user_count_str": "0"},
    }
    parser = DouyinParser()
    monkeypatch.setattr(
        parser, "request", _FakeClient((LIVE_PAGE, _page_html(room_info)), (REFLOW_API, httpx.ReadTimeout("boom")))
    )

    keyword, searched = parser.search_url(LIVE_WEB_URL)
    result = await parser.parse(keyword, searched)

    assert result.text == "直播中"
    assert result.author is not None
    assert result.author.name == "抖音主播"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "rejected",
    [
        pytest.param(_PARAMS_ERROR, id="with-message"),
        pytest.param({"status_code": 10011, "data": None}, id="data-none"),
    ],
)
async def test_parse_live_web_rid_not_found_tip(monkeypatch, rejected):
    """不存在的短号: 页面渲染占位 + 接口判定 ID 无效 → TipException, 不进重试队列。"""
    from nonebot_plugin_parser.parsers import DouyinParser
    from nonebot_plugin_parser.exception import TipException

    parser = DouyinParser()
    client = _FakeClient((LIVE_PAGE, _page_html(_PAGE_ROOMINFO_PLACEHOLDER)), (REFLOW_API, rejected))
    monkeypatch.setattr(parser, "request", client)

    keyword, searched = parser.search_url(LIVE_WEB_URL)
    with pytest.raises(TipException, match="直播间不存在"):
        await parser.parse(keyword, searched)
    assert client.trail() == [(LIVE_WEB_URL, None), (REFLOW_API, WEB_RID)]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "rejected",
    [
        pytest.param(_PARAMS_ERROR, id="with-message"),
        pytest.param({"status_code": 10011, "data": None}, id="data-none"),
    ],
)
async def test_parse_live_reflow_not_found_tip_never_fetches_page(monkeypatch, rejected):
    """不存在的真实 room_id: 接口判定 ID 无效即确定性拒绝 → TipException, 且不去抓页面。"""
    from nonebot_plugin_parser.parsers import DouyinParser
    from nonebot_plugin_parser.exception import TipException

    parser = DouyinParser()
    # 页面路由故意给真实数据: 若实现去抓了页面, 行为就会变化, 用例当场失败
    client = _FakeClient((REFLOW_API, rejected), (LIVE_PAGE, _page_html(_PAGE_ROOMINFO_LIVING)))
    monkeypatch.setattr(parser, "request", client)

    keyword, searched = parser.search_url(REFLOW_URL)
    with pytest.raises(TipException, match="直播间不存在"):
        await parser.parse(keyword, searched)
    assert client.trail() == [(REFLOW_API, ROOM_ID)], "reflow 形态不得抓房间页 (页面不认真实 room_id, 只有占位)"


@pytest.mark.asyncio
@pytest.mark.parametrize("api_failure", _API_FAILURES)
async def test_parse_live_reflow_api_failure_is_retryable(monkeypatch, api_failure):
    """reflow 形态接口没问出结果 (超时/空响应/结构异常/拒绝访问): 必须是可重试失败。

    房间页不认真实 room_id, 一律渲染「未知房间」占位 —— reflow 形态若在接口故障时
    去抓页面, 瞬时故障就会被占位页误判成「直播间不存在」(不重试、不进 L2)。
    """
    from nonebot_plugin_parser.parsers import DouyinParser
    from nonebot_plugin_parser.exception import TipException, ParseException

    parser = DouyinParser()
    client = _FakeClient((REFLOW_API, api_failure), (LIVE_PAGE, _page_html(_PAGE_ROOMINFO_PLACEHOLDER)))
    monkeypatch.setattr(parser, "request", client)

    keyword, searched = parser.search_url(REFLOW_URL)
    with pytest.raises(ParseException, match="未返回房间数据") as exc_info:
        await parser.parse(keyword, searched)
    assert not isinstance(exc_info.value, TipException)
    assert client.trail() == [(REFLOW_API, ROOM_ID)], "不得抓页面"


@pytest.mark.asyncio
async def test_parse_live_web_rid_placeholder_with_api_outage_is_retryable(monkeypatch):
    """占位页 + 接口没问出结果: 缺一个信号就不能断言「不存在」。"""
    from nonebot_plugin_parser.parsers import DouyinParser
    from nonebot_plugin_parser.exception import TipException, ParseException

    parser = DouyinParser()
    client = _FakeClient((LIVE_PAGE, _page_html(_PAGE_ROOMINFO_PLACEHOLDER)), (REFLOW_API, httpx.ConnectError("boom")))
    monkeypatch.setattr(parser, "request", client)

    keyword, searched = parser.search_url(LIVE_WEB_URL)
    with pytest.raises(ParseException, match="未返回房间数据") as exc_info:
        await parser.parse(keyword, searched)
    assert not isinstance(exc_info.value, TipException)


@pytest.mark.asyncio
@pytest.mark.parametrize("empty_body", [False, True], ids=["no-room-key", "empty-room-body"])
async def test_parse_live_web_rid_page_room_without_body_uses_page_room_id(monkeypatch, fake_img_download, empty_body):
    """页面给了 roomId 却没有 room 主体 (缺键 / 空对象): 拿这个 roomId 去问接口 (而不是拿短号), 问到了就出卡片。"""
    from nonebot_plugin_parser.parsers import DouyinParser
    from nonebot_plugin_parser.exception import TipException, ParseException

    parser = DouyinParser()
    page = _page_html(
        {"roomId": WEB_ROOM_ID, "web_rid": WEB_RID, "anchor": OWNER} | ({"room": {}} if empty_body else {})
    )
    client = _FakeClient((LIVE_PAGE, page), (REFLOW_API, _api_payload(WEB_ROOM_ID)))
    monkeypatch.setattr(parser, "request", client)

    keyword, searched = parser.search_url(LIVE_WEB_URL)
    result = await parser.parse(keyword, searched)
    assert client.trail() == [(LIVE_WEB_URL, None), (REFLOW_API, WEB_ROOM_ID)]
    assert result.img_contents, "封面缺失"
    assert result.author.name == "一只鱼笨笨", "空 room 主体不能出成「抖音主播/抖音直播间」的空卡片"

    # 接口也判定无效: 既不是占位也不是可用数据, 属结构异常, 可重试而非「不存在」
    client = _FakeClient((LIVE_PAGE, page), (REFLOW_API, _PARAMS_ERROR))
    monkeypatch.setattr(parser, "request", client)
    with pytest.raises(ParseException, match="缺 room 主体") as exc_info:
        await parser.parse(keyword, searched)
    assert not isinstance(exc_info.value, TipException)


@pytest.mark.asyncio
async def test_parse_live_web_rid_layout_default_without_verdict_is_retryable(monkeypatch):
    """页面只有非空的布局默认态 (没有 web_rid 回显): 不是对短号的判定, 不能报「不存在」。"""
    from nonebot_plugin_parser.parsers import DouyinParser
    from nonebot_plugin_parser.exception import TipException, ParseException

    parser = DouyinParser()
    page = _page_html(None, layout_roominfo={"roomId": "", "liveStatus": "normal"})
    monkeypatch.setattr(parser, "request", _FakeClient((LIVE_PAGE, page), (REFLOW_API, _PARAMS_ERROR)))

    keyword, searched = parser.search_url(LIVE_WEB_URL)
    with pytest.raises(ParseException, match="未返回房间数据") as exc_info:
        await parser.parse(keyword, searched)
    assert not isinstance(exc_info.value, TipException)


@pytest.mark.asyncio
async def test_parse_live_web_rid_falls_back_to_api_when_page_unavailable(monkeypatch, fake_img_download):
    """页面没给出数据 (验证页/结构变更) 时, 兜底拿短号当真实 room_id 问接口。"""
    from nonebot_plugin_parser.parsers import DouyinParser

    parser = DouyinParser()
    client = _FakeClient(
        (LIVE_PAGE, "<html><script>var __ac_nonce='x'</script></html>"), (REFLOW_API, _api_payload(WEB_RID))
    )
    monkeypatch.setattr(parser, "request", client)

    keyword, searched = parser.search_url(LIVE_WEB_URL)
    result = await parser.parse(keyword, searched)

    assert client.trail() == [(LIVE_WEB_URL, None), (REFLOW_API, WEB_RID)]
    assert result.title == "一只鱼笨笨正在直播"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "page_payload",
    [
        # 风控验证页 / 结构变更: 页面照常 200 但没有流式分片
        "<html><script>var __ac_nonce='x'</script></html>",
        pytest.param(httpx.ConnectError("boom"), id="page-http-error"),
    ],
)
async def test_parse_live_sources_unavailable_is_retryable(monkeypatch, page_payload):
    """页面与接口都拿不到数据是可重试失败: 不能再像旧实现那样误报「直播间不存在」。"""
    from nonebot_plugin_parser.parsers import DouyinParser
    from nonebot_plugin_parser.exception import TipException, ParseException

    parser = DouyinParser()
    client = _FakeClient((LIVE_PAGE, page_payload), (REFLOW_API, _PARAMS_ERROR))
    monkeypatch.setattr(parser, "request", client)

    keyword, searched = parser.search_url(LIVE_WEB_URL)
    with pytest.raises(ParseException, match="未返回房间数据") as exc_info:
        await parser.parse(keyword, searched)
    assert not isinstance(exc_info.value, TipException)


def test_extract_live_roominfo_skips_default_state_and_handles_escaped_json():
    """页面提取: 跳过布局默认态的 roomInfo, JSON 解码对引号/花括号/反斜杠稳。"""
    from nonebot_plugin_parser.parsers.douyin import _extract_live_roominfo

    tricky_title = '他说："好{了}" & \\n 第二行'
    room_info = {**_PAGE_ROOMINFO_LIVING, "room": {**_PAGE_ROOMINFO_LIVING["room"], "title": tricky_title}}
    assert _extract_live_roominfo(_page_html(room_info)) == room_info
    # 布局默认态即使非空 (无 room 主体 / room 是空对象) 也不能抢在真实数据前被取走
    noisy_layout = {"roomId": "", "liveStatus": "normal", "emojiList": []}
    assert _extract_live_roominfo(_page_html(room_info, layout_roominfo=noisy_layout)) == room_info
    assert _extract_live_roominfo(_page_html(room_info, layout_roominfo={"roomId": "", "room": {}})) == room_info
    # 占位页同样能提取 (判定留给调用方)
    assert _extract_live_roominfo(_page_html(_PAGE_ROOMINFO_PLACEHOLDER)) == _PAGE_ROOMINFO_PLACEHOLDER


def test_extract_live_roominfo_joins_split_rows_and_skips_junk():
    """分片行被拆开 / 收尾带分号 / 夹着坏 JSON 与非 1 类分片, 都能取到真实房间数据。"""
    from nonebot_plugin_parser.parsers.douyin import _extract_live_roominfo

    row = _route_row(_PAGE_ROOMINFO_LIVING)
    cut = row.index('"roomInfo"') + 40
    decoy = _script(f"self.__pace_f.push({json.dumps([2, _route_row({'room': {'id_str': 'decoy'}})])})")
    broken = _script("self.__pace_f.push([1," + json.dumps('{"roomStore":{"roomInfo":{"broken":') + "])")
    html = (
        "<html><body>"
        f"{broken}{decoy}"
        f"{_pace_push(row[:cut], terminator=';')}{_pace_push(row[cut:], terminator=' ')}"
        "</body></html>"
    )
    assert _extract_live_roominfo(html) == _PAGE_ROOMINFO_LIVING


def test_extract_live_roominfo_returns_none_without_usable_pushes():
    from nonebot_plugin_parser.parsers.douyin import _extract_live_roominfo

    assert _extract_live_roominfo("<html><body>请稍后</body></html>") is None
    # 分片参数不是合法 JSON (JS 专有转义) 时跳过该分片, 不抛异常
    assert _extract_live_roominfo(r'<script>self.__pace_f.push([1,"\x41"])</script>') is None
    # 嵌套过深时 json 抛 RecursionError (不是 ValueError), 同样跳过
    deep = _script("self.__pace_f.push(" + "[" * 5000 + "]" * 5000 + ")")
    assert _extract_live_roominfo(deep) is None
    # 只有空的布局默认态
    assert _extract_live_roominfo(_page_html(None)) is None


def test_extract_live_roominfo_tolerates_key_order_and_filters_other_rooms():
    """roomInfo 不是 roomStore 的第一个键也能取; 页面内嵌别的房间时按 web_rid 过滤。"""
    from nonebot_plugin_parser.parsers.douyin import _extract_live_roominfo

    store = json.dumps({"emojiList": [], "roomInfo": _PAGE_ROOMINFO_LIVING})
    row = 'd:["$","$L12",null,{"state":{"roomStore":' + store + "}}]"
    other_room = {**_PAGE_ROOMINFO_LIVING, "web_rid": "999999999", "roomId": "1111111111111111111"}
    html = (
        "<html><body>"
        + _pace_push(_route_row(other_room))
        + _script("self.__pace_f.push (" + json.dumps([1, row]) + ")")
        + "</body></html>"
    )

    assert _extract_live_roominfo(html, WEB_RID) == _PAGE_ROOMINFO_LIVING
    assert _extract_live_roominfo(html, "999999999") == other_room
    assert _extract_live_roominfo(html)["web_rid"] == "999999999", "不给 web_rid 就不过滤, 取首个带 room 主体的"


def test_is_room_living_matrix():
    """判活: status 终态优先, 其次看 finish_time 是否久远; 判定不依赖本机时钟。"""
    from nonebot_plugin_parser.parsers.douyin import _is_room_living

    now = SERVER_NOW
    assert _is_room_living({"status": 2, "finish_time": 0}, now)
    assert _is_room_living({"status": 2, "finish_time": now - 20}, now), "在播: finish_time 跟随服务端时间"
    assert _is_room_living({"status": "2", "finish_time": str(now - 20)}, now), "数值字符串形态"
    assert _is_room_living({"status": 2, "finish_time": now - STALE_WINDOW + 1}, now)
    assert not _is_room_living({"status": 2, "finish_time": now - STALE_WINDOW - 1}, now), "刚下播未翻终态"
    assert not _is_room_living({"status": 4, "finish_time": now - 20}, now)
    for odd in ("nan", "-inf", float("nan"), -1, True, None, "garbage", 10**400):
        assert _is_room_living({"status": 2, "finish_time": odd}, now), f"finish_time={odd!r} 按「没有结束时间」处理"


@pytest.mark.asyncio
async def test_parse_live_reflow_server_time_in_seconds(monkeypatch, fake_img_download):
    """接口 extra.now 若以秒下发就不能再除以 1000 (否则任何房间都被判成在播)。"""
    from nonebot_plugin_parser.parsers import DouyinParser

    parser = DouyinParser()
    payload = {**_api_payload(status=2, finish_time=SERVER_NOW - 3600), "extra": {"now": SERVER_NOW}}
    monkeypatch.setattr(parser, "request", _FakeClient((REFLOW_API, payload)))

    keyword, searched = parser.search_url(REFLOW_URL)
    result = await parser.parse(keyword, searched)

    assert result.text == "已下播"


@pytest.mark.asyncio
async def test_parse_live_real_reflow(fake_img_download):
    """线上回归：真实 reflow/info 直连，下播房间仍应返回封面卡片。"""
    from nonebot_plugin_parser.parsers import DouyinParser

    parser = DouyinParser()
    keyword, searched = parser.search_url(REFLOW_URL)
    try:
        result = await parser.parse(keyword, searched)
    except Exception as e:
        pytest.skip(f"直播间接口不可用或被风控，跳过: {e}")

    assert result.img_contents, "封面缺失"
    assert result.title, "标题为空"


@pytest.mark.asyncio
async def test_parse_live_real_web_rid(fake_img_download):
    """线上回归：真实 live.douyin.com/<web_rid> 页面 → 真实 room_id → 接口, 全链路真实网络。"""
    from nonebot_plugin_parser.parsers import DouyinParser

    parser = DouyinParser()
    keyword, searched = parser.search_url(LIVE_WEB_URL)
    try:
        result = await parser.parse(keyword, searched)
    except Exception as e:
        pytest.skip(f"直播间接口/页面不可用或被风控，跳过: {e}")

    assert result.title, "标题为空"
    assert result.text == "已下播" or re.fullmatch(r"直播中 · \S+ 人观看", result.text), f"状态文案异常: {result.text}"
