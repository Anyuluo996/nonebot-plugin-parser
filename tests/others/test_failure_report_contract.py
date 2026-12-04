"""失败上报的客户端-服务端契约测试。

背景（2026-12 审计坐实）：客户端上报的是 handler 正则的匹配片段（多数不带 scheme，
约 17 条根本不含域名），服务端却按 ``urlparse().hostname`` 判白名单 —— 两端各自
演进、没有任何测试把它们连起来，结果 11 个主流平台样本全部 403，客户端还把被拒
的记录标成「已上报」永久丢弃。

本文件在进程内加载**真实的** ``deploy/failure-server/server.py``，用**真实的**
handler 正则取匹配片段，走**真实的** ``extract_report_url()``，再 POST。任何一个
handler 的样本被服务端拒收都会在这里失败。

``API_KEY`` 用含非十六进制字符的占位串；每个用例前清空服务端的限流桶。
"""

import importlib.util
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SERVER_PATH = _REPO_ROOT / "deploy" / "failure-server" / "server.py"

# 每个已注册 handler keyword 至少一条样本消息（假 ID）。新增 keyword 必须补样本。
SAMPLES: dict[str, str] = {
    # acfun
    "acfun.cn": "https://www.acfun.cn/v/ac44455666",
    # bilibili
    "b23.tv": "https://b23.tv/S9DodEM?share_medium=android",
    "bili2233": "https://bili2233.cn/BV1xx411c7mD",
    "BV": "BV1xx411c7mD 2",
    "/BV": "https://www.bilibili.com/video/BV1xx411c7mD?p=1",
    "av": "av170001",
    "/av": "https://www.bilibili.com/video/av170001",
    "/dynamic/": "https://t.bilibili.com/dynamic/123456789",
    "t.bili": "https://t.bilibili.com/123456789",
    "/opus/": "https://www.bilibili.com/opus/123456789",
    "live.bili": "https://live.bilibili.com/21452505",
    "/favlist": "https://space.bilibili.com/1234567/favlist?fid=1234568",
    "/read/": "https://www.bilibili.com/read/cv12345678",
    # buff
    "buff.163.com/s/news-detail_share.html": (
        "https://buff.163.com/s/news-detail_share.html?game=dota2&article_id=123456&comment_type=211"
    ),
    "buff.163.com/s/preview_share.html": "https://buff.163.com/s/preview_share.html?game=dota2&preview_id=AbC123dEf",
    # coolapk
    "coolapk1s.com/feed/": "https://coolapk1s.com/feed/1234567",
    "www.coolapk.com/feed/": "https://www.coolapk.com/feed/1234567",
    "coolapk.com/feed/": "http://coolapk.com/feed/1234567",
    # douyin
    "v.douyin": "https://v.douyin.com/iY7sabcD/",
    "jx.douyin": "https://jx.douyin.com/abc123DEF",
    "douyin": "https://www.douyin.com/video/7123456789012345678",
    "iesdouyin": "https://www.iesdouyin.com/share/video/7123456789012345678/",
    "m.douyin": "https://m.douyin.com/share/note/7123456789012345678",
    "jingxuan.douyin": "https://jingxuan.douyin.com/m/slides/7123456789012345678",
    "webcast.amemv": "https://webcast.amemv.com/douyin/webcast/reflow/7123456789012345678",
    "live.douyin": "https://live.douyin.com/7123456789012345678",
    # duitang
    "duitang.com/blog": "https://www.duitang.com/blog/?id=1234567",
    "duitang.com/atlas": "https://www.duitang.com/atlas/?id=1234567",
    # 小黑盒
    "xiaoheihe.cn/app/bbs": "https://www.xiaoheihe.cn/app/bbs/link/abc123DEF",
    "xiaoheihe.cn/bbs/post_share": "https://www.xiaoheihe.cn/bbs/post_share?link_id=abc123DEF",
    "xiaoheihe.cn/v3/bbs/app/api/web/share": "https://api.xiaoheihe.cn/v3/bbs/app/api/web/share?link_id=abc123DEF",
    # 红果
    "novelquickapp.com/s/": "https://app.novelquickapp.com/s/abc123DEF/",
    "novelquickapp.com/hongguo": "https://h5.novelquickapp.com/hongguo/ug/pages/videoPlay?book_id=123",
    "applink.novelquickapp": "https://applink.novelquickapp.com/hongguo?book_id=123",
    "hongguoduanju.com": "https://hongguoduanju.com/h5/abc123",
    "免费好剧，尽在红果": "《长夜余火》精彩片段免费好剧，尽在红果",
    # 虎扑
    "m.hupu.com/bbs-share": "https://m.hupu.com/bbs-share/12345678.html",
    "bbs.hupu.com": "https://bbs.hupu.com/12345678.html",
    "m.hupu.com/bbs": "https://m.hupu.com/bbs/12345678.html",
    # pixivision
    "articleId%3D": "https://www.pixivision.net/zh/a/9876?articleId%3D9876",
    "mainid%3D": "https://www.pixivision.net/zh/a/9876?mainid%3D9876",
    # 快手
    "v.kuaishou": "https://v.kuaishou.com/abcDEF123",
    "kuaishou": "https://www.kuaishou.com/short-video/3xabc123",
    "chenzhongtech": "https://v.m.chenzhongtech.com/fw/long_video/abc",
    # 酷狗
    "kugou.com": "https://www.kugou.com/share/abc123DEF.html",
    # LOFTER
    "s.lofter.com": "https://s.lofter.com/-s/AbCdEf12345",
    "lofter.com": "https://example.lofter.com/post/1a2b3c4d_5e6f7a8b",
    # 网易云
    "music.163.com": "https://music.163.com/song?id=123456&userid=1",
    "163cn.tv": "https://163cn.tv/abc123DEF",
    # NGA
    "nga": "https://bbs.nga.cn/read.php?tid=12345678",
    # pixiv
    "pixiv.net": "https://www.pixiv.net/artworks/12345678",
    # QQ 音乐
    "y.qq.com": "https://y.qq.com/n/ryqq/songDetail/003OUlho2AbCd",
    "playsong.html": "https://i.y.qq.com/v8/playsong.html?songmid=003OUlho2AbCd",
    "fcgi-bin/u": "https://c6.y.qq.com/base/fcgi-bin/u?__=AbCd123",
    # 汽水音乐
    "qishui.douyin.com": "https://qishui.douyin.com/s/AbCd123/",
    "music.douyin.com": "https://music.douyin.com/qishui/share/track?track_id=123456",
    # telegram
    "t.me": "https://t.me/somechannel/123",
    # 贴吧
    "tieba.baidu.com": "https://tieba.baidu.com/p/1234567890",
    # tiktok
    "tiktok": "https://www.tiktok.com/@example_user/video/1234567890123456789",
    # 微博
    "weibo.com/tv": "https://weibo.com/tv/show/1034:1234567890?mid=1234567890",
    "video.weibo": "https://video.weibo.com/show?fid=1034:1234567890",
    "m.weibo.cn": "https://m.weibo.cn/status/AbCdEf123",
    "weibo.com": "https://weibo.com/1234567890/AbCdEf123",
    "mapp.api.weibo": "https://mapp.api.weibo.cn/fx/abc123DEF.html",
    "weibo.com/ttarticle": "https://weibo.com/ttarticle/p/show?id=1234567890",
    "weibo.com/article": "https://weibo.com/article/m/show/id/1234567890",
    # X
    "twitter.com": "https://twitter.com/example_user/status/1234567890",
    "x.com": "https://x.com/example_user/status/1234567890",
    # 小红书
    "xhslink.com": "https://xhslink.com/a/AbCd123",
    "xhslink.cn": "https://xhslink.cn/a/AbCd123",
    "xiaohongshu.com": "https://www.xiaohongshu.com/explore/65abc123?xsec_token=AbCd123",
    # youtube
    "youtu": "https://youtu.be/abcdefghijk",
    "youtube": "https://www.youtube.com/watch?v=abcdefghijk",
    # 知乎
    "zhuanlan.zhihu.com": "https://zhuanlan.zhihu.com/p/123456789",
    "www.zhihu.com": "https://www.zhihu.com/question/123456789/answer/987654321",
}


@pytest.fixture(scope="session")
def server(tmp_path_factory):
    """进程内加载真实的 server.py，并用 TestClient 走完 startup。"""
    from fastapi.testclient import TestClient

    patch = pytest.MonkeyPatch()
    # 占位 key：长度够过启动校验即可，含非十六进制字符
    patch.setenv("API_KEY", "contract-test-key-not-hex-Zz-0000000000")
    patch.setenv("DATA_DIR", str(tmp_path_factory.mktemp("failure-server-data")))
    try:
        spec = importlib.util.spec_from_file_location("failure_server_under_test", _SERVER_PATH)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with TestClient(module.app) as client:
            yield module, client
    finally:
        patch.undo()


def _post(server, url: str, platform: str = "bilibili"):
    """清空限流桶后发一次上报，返回响应。"""
    module, client = server
    module._rate_buckets.clear()
    return client.post("/api/report", json={"url": url, "platform": platform, "error": "ParseException: boom"})


def test_every_registered_keyword_is_covered(server):
    """样本表与真实注册的 keyword 一一对应：新增 handler 没补样本、或样本过期，都在这里失败。"""
    from nonebot_plugin_parser.parsers import BaseParser

    registered: dict[str, type] = {}
    for cls in BaseParser.get_all_subclass():
        if not cls.__module__.startswith("nonebot_plugin_parser.parsers"):
            continue  # 测试桩
        for keyword, _pattern in cls._key_patterns:
            registered.setdefault(keyword, cls)

    missing = sorted(set(registered) - set(SAMPLES))
    stale = sorted(set(SAMPLES) - set(registered))
    assert not missing, f"以下 handler keyword 缺上报样本，请补到 SAMPLES: {missing}"
    assert not stale, f"SAMPLES 里有已不存在的 keyword，请删除: {stale}"
    assert len(registered) >= 70, f"注册的 keyword 数量异常偏少: {len(registered)}"


def test_real_handler_matches_are_accepted(server):
    """每个 handler：真实规则匹配 → extract_report_url → POST 真实服务端，必须 200。"""
    from nonebot_plugin_parser.parsers import BaseParser
    from nonebot_plugin_parser.failure_reporter import extract_report_url

    rejected: list[str] = []
    checked = 0
    for cls in BaseParser.get_all_subclass():
        if not cls.__module__.startswith("nonebot_plugin_parser.parsers"):
            continue
        for keyword, pattern in cls._key_patterns:
            searched = pattern.search(SAMPLES[keyword])
            assert searched is not None, f"样本不匹配真实规则: keyword={keyword!r}"
            report_url = extract_report_url(searched)
            resp = _post(server, report_url, cls.platform.name)
            checked += 1
            if resp.status_code != 200:
                rejected.append(f"{keyword!r} -> {report_url!r} [{resp.status_code}] {resp.text[:80]}")
    assert checked == len(SAMPLES)
    assert not rejected, "以下 handler 的上报被服务端拒收:\n" + "\n".join(rejected)


@pytest.mark.parametrize(
    "fragment",
    [
        "b23.tv/abc123",
        "x.com/example_user/status/1234567890",
        "live.bilibili.com/21452505",
        "coolapk1s.com/feed/1234567",
        "y.qq.com/n/ryqq/songDetail/003OUlho2AbCd",
        "www.kugou.com/share/abc123DEF.html",
    ],
)
def test_scheme_less_match_fragment_is_accepted(server, fragment):
    """不带 scheme 的匹配片段（旧服务端 urlparse 得到空域名直接 403）。"""
    assert _post(server, fragment).status_code == 200


@pytest.mark.parametrize(
    "fragment",
    [
        "BV1xx411c7mD",
        "av170001",
        "favlist?fid=1234568",
        "link/abc123DEF",
        "link_id=abc123DEF",
        "bbs-share/12345678.html",
        "12345678.html",
        "articleId%3D9876",
        "post/1a2b3c4d_5e6f7a8b",
        "tid=12345678",
        "id=1234567890",
        "/id/1234567890",
        "explore/65abc123?xsec_token=AbCd123",
        "playsong.html?songmid=003OUlho2AbCd",
        "《长夜余火》精彩片段免费好剧，尽在红果",
    ],
)
def test_host_less_match_fragment_is_accepted(server, fragment):
    """不含域名的匹配片段：靠 platform 枚举校验放行。"""
    assert _post(server, fragment).status_code == 200


@pytest.mark.parametrize(
    "url",
    [
        "https://evil.example/x",
        "https://www.bilibili.com.evil.example/x",
        "https://evilbilibili.com/x",
        "https:///no-host",  # 带 scheme 却给不出域名
        "https://1.2.3.4/x",  # IP 字面量
        "1.2.3.4/x",
        "https://[::1]/x",
        "evil.example/x",
    ],
)
def test_disallowed_or_invalid_host_is_rejected(server, url):
    assert _post(server, url).status_code == 403


def test_subdomain_of_whitelisted_host_is_accepted(server):
    assert _post(server, "https://i.y.qq.com/v8/playsong.html?songmid=abc", "qqmusic").status_code == 200
    assert _post(server, "https://api.xiaoheihe.cn/v3/bbs/app/api/web/share?link_id=abc", "heybox").status_code == 200


def test_unknown_platform_is_unprocessable(server):
    resp = _post(server, "BV1xx411c7mD", platform="not-a-platform")
    assert resp.status_code == 422


def test_rejected_does_not_consume_rate_quota(server):
    """403 在限流之前返回，不消耗额度：连续 10 次 403 之后合法上报仍是 200。"""
    for _ in range(10):
        assert _post(server, "https://evil.example/x").status_code == 403
    _module, client = server
    for _ in range(10):
        # 不清桶：若 403 消耗额度，第 6 次起就会变成 429
        resp = client.post("/api/report", json={"url": "https://evil.example/x", "platform": "bilibili", "error": "e"})
        assert resp.status_code == 403
    ok = client.post("/api/report", json={"url": "https://b23.tv/abc123", "platform": "bilibili", "error": "e"})
    assert ok.status_code == 200


def test_rate_limit_and_client_budget(server):
    """服务端每 IP 每分钟 5 条；客户端每轮上报条数必须给双实例同出口 IP 留余量。"""
    module, client = server
    module._rate_buckets.clear()
    codes = [
        client.post(
            "/api/report", json={"url": f"https://b23.tv/rl{i}", "platform": "bilibili", "error": "e"}
        ).status_code
        for i in range(6)
    ]
    assert codes == [200] * 5 + [429]

    from nonebot_plugin_parser import failure_retry

    assert failure_retry._MAX_REPORTS_PER_RUN * 2 < module._RATE_LIMIT


def test_extract_host_contract(server):
    """_extract_host 的三态：合法域名 / None（判定不出）/ 空串（带 scheme 的非法 URL）。"""
    module, _client = server
    assert module._extract_host("HTTPS://WWW.Bilibili.COM/x?a=1") == "www.bilibili.com"
    assert module._extract_host("b23.tv/abc") == "b23.tv"
    assert module._extract_host("BV1xx411c7mD") is None
    assert module._extract_host("favlist?fid=1") is None
    assert module._extract_host("123.html") is None
    assert module._extract_host("playsong.html?songmid=abc") is None
    assert module._extract_host("https://") == ""
    assert module._extract_host("https://[::1]/x") == ""
