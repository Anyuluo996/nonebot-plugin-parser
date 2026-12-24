"""抖音 filter_detail 过滤提示测试。

背景 (2026-12-24 生产案例 7722467273815151720): 好友可见作品 detail API
返回 ``aweme_detail: null`` + ``filter_detail.filter_reason=status_friend_see``,
此前用户看到的是带内部码的笼统文案「抖音未向网页端开放该内容
(status_friend_see)」。适配后:

1. 权限类 reason (status_friend_see / status_self_see) 命中
   PERMISSION_FILTER_TIPS 固定文案;
2. 未收录 reason 落服务端自带 detail_msg 中文文案;
3. 无 detail_msg 再退回通用 reason 提示;
4. story 分支优先级与兜底链由 test_douyin*.py 既有用例覆盖, 本文件不重复。

实测依据: status_friend_see 在 open-api 与 App 端点均 aweme_detail: null,
服务端权限判定游客态无解, 只做文案适配不重试。
注: 测试函数内 import (收集期 nonebot 尚未 init, 见 tests/conftest.py)。
"""

import json

import pytest


def _raw(data) -> bytes:
    return json.dumps(data, ensure_ascii=False).encode()


def _friend_see_response() -> bytes:
    """2026-12-24 线上 status_friend_see 实际响应形态 (截取关键字段)。"""
    return _raw(
        {
            "aweme_detail": None,
            "filter_detail": {
                "aweme_id": "7722467273815151720",
                "detail_msg": "因作品权限设置，暂时无法查看，去看看其他作品吧",
                "filter_reason": "status_friend_see",
                "notice": "作品暂时无法查看",
            },
            "status_code": 0,
        }
    )


def test_extract_filter_detail_msg():
    from nonebot_plugin_parser.parsers.douyin import slides

    assert slides.extract_filter_detail_msg(_friend_see_response()) == "因作品权限设置，暂时无法查看，去看看其他作品吧"
    assert slides.extract_filter_detail_msg(_raw({"filter_detail": {}})) == ""
    assert slides.extract_filter_detail_msg(_raw({"status_code": 0})) == ""
    assert slides.extract_filter_detail_msg(b"not json") == ""


def test_permission_tips_cover_friend_see():
    from nonebot_plugin_parser.parsers.douyin import slides

    assert "仅好友可见" in slides.PERMISSION_FILTER_TIPS["status_friend_see"]


def _pin_no_extras(monkeypatch):
    """钉住凭据/设备参数全空, 请求链收敛为 open-api 首个形态即返回。"""
    monkeypatch.setattr("nonebot_plugin_parser.parsers.douyin.ttwid.get_effective_credential", lambda: None)
    monkeypatch.setattr("nonebot_plugin_parser.parsers.douyin.ttwid.get_effective_uifid", lambda: None)
    monkeypatch.setattr("nonebot_plugin_parser.config.pconfig.parser_douyin_app_device_profile", None)


class _Resp:
    def __init__(self, content: bytes):
        self.status_code = 200
        self.content = content

    def raise_for_status(self):
        return None


@pytest.mark.asyncio
async def test_parse_slides_friend_see_tip(monkeypatch):
    """好友可见作品 → 固定权限文案, 不暴露内部 reason 码。"""
    from nonebot_plugin_parser.parsers import DouyinParser
    from nonebot_plugin_parser.exception import TipException

    _pin_no_extras(monkeypatch)

    async def fake_request(_self, _url, **_kw):
        return _Resp(_friend_see_response())

    monkeypatch.setattr(DouyinParser, "request", fake_request)

    parser = DouyinParser()
    with pytest.raises(TipException, match="仅好友可见"):
        await parser.parse_slides("7722467273815151720")


@pytest.mark.asyncio
async def test_parse_slides_self_see_tip(monkeypatch):
    """仅自己可见作品 → 同链路命中另一条固定权限文案。"""
    from nonebot_plugin_parser.parsers import DouyinParser
    from nonebot_plugin_parser.exception import TipException

    _pin_no_extras(monkeypatch)

    async def fake_request(_self, _url, **_kw):
        return _Resp(_raw({"filter_detail": {"filter_reason": "status_self_see"}, "status_code": 0}))

    monkeypatch.setattr(DouyinParser, "request", fake_request)

    parser = DouyinParser()
    with pytest.raises(TipException, match="仅自己可见"):
        await parser.parse_slides("7722467273815151720")


@pytest.mark.asyncio
async def test_parse_slides_unknown_reason_uses_detail_msg(monkeypatch):
    """未收录 reason → 透传服务端 detail_msg 人话文案。"""
    from nonebot_plugin_parser.parsers import DouyinParser
    from nonebot_plugin_parser.exception import TipException

    _pin_no_extras(monkeypatch)

    async def fake_request(_self, _url, **_kw):
        return _Resp(
            _raw(
                {
                    "filter_detail": {"filter_reason": "some_new_filter", "detail_msg": "因作者设置，暂时无法查看"},
                    "status_code": 0,
                }
            )
        )

    monkeypatch.setattr(DouyinParser, "request", fake_request)

    parser = DouyinParser()
    with pytest.raises(TipException, match="因作者设置"):
        await parser.parse_slides("7722467273815151720")


@pytest.mark.asyncio
async def test_parse_slides_unknown_reason_without_msg_falls_back(monkeypatch):
    """未收录 reason 且无 detail_msg → 保留原通用提示。"""
    from nonebot_plugin_parser.parsers import DouyinParser
    from nonebot_plugin_parser.exception import TipException

    _pin_no_extras(monkeypatch)

    async def fake_request(_self, _url, **_kw):
        return _Resp(_raw({"filter_detail": {"filter_reason": "copyright_foreign"}, "status_code": 0}))

    monkeypatch.setattr(DouyinParser, "request", fake_request)

    parser = DouyinParser()
    with pytest.raises(TipException, match="copyright_foreign"):
        await parser.parse_slides("7722467273815151720")
