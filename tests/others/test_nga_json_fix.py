r"""NGA JSON 响应清洗的行为测试（CI 实测 NGA 偶发返回非法 \uXXXX 导致 JSONDecodeError）。

原 tests/parsers/test_nga_json_fix.py 在测试文件内复刻了一份清洗正则再自我断言,
实际是对测试自身代码的断言; 迁入 tests/others 时改为直接调用
``NGAParser._parse_json_payload`` 真实实现, 断言行为而非源码文本。
"""

import pytest


def _payload(text: str) -> dict:
    from nonebot_plugin_parser.parsers import NGAParser

    return NGAParser._parse_json_payload(text)


def test_plain_json_passthrough():
    """合法 JSON 直接解析, 内容原样保留"""
    data = _payload('{"content":"\\u4f60\\u597d"}')
    assert data["content"] == "你好"


def test_window_prefix_stripped():
    """带 ``window.xxx=`` JS 赋值前缀的响应体取首个 JSON 对象"""
    data = _payload('window.ngaJsData = {"thread":{"tid":123}};')
    assert data["thread"]["tid"] == 123


def test_invalid_u_escape_sanitized():
    r"""非法 \u 转义（如 \u 后跟非 hex）被清洗后能解析, 不抛 JSONDecodeError"""
    data = _payload(r'{"content":"a \uXYZ b"}')
    assert "a" in data["content"]
    assert "b" in data["content"]


def test_mixed_valid_and_invalid_escape():
    r"""混合合法与非法 \u 转义"""
    data = _payload(r'{"a":"\u4f60 \uXYZ \u597d"}')
    assert "你" in data["a"]
    assert "好" in data["a"]


def test_trailing_junk_rescued_by_balanced_brace_fallback():
    """JSON 对象后跟杂散文本时, 按平衡花括号截取兜底"""
    data = _payload('{"content":"正文"} window.console && console.log("x");')
    assert data["content"] == "正文"


def test_not_json_raises():
    """响应体没有 JSON 对象时抛 ParseException"""
    from nonebot_plugin_parser.exception import ParseException

    with pytest.raises(ParseException):
        _payload("<html>not json at all</html>")
