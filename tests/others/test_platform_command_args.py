"""平台控制命令的参数解析与禁用逻辑测试。

原 tests/ 根目录调试脚本, F17 迁移时剔除了仅断言 ``str.strip()`` 等字符串
基本操作的用例(对产品代码零覆盖), 只保留走真实 ``filter`` 函数的行为用例。

注意: 插件一律在测试函数内 import (收集期 nonebot 尚未 init, 顶层 import
会炸 localstore, 见 tests/conftest.py)。
"""


class TestPlatformNameMapping:
    """测试平台名称映射"""

    def test_bilibili_aliases(self):
        """测试 B站 别名"""
        from nonebot_plugin_parser.matchers.filter import get_platform_display_name

        assert get_platform_display_name("bilibili") == "bilibili"
        assert get_platform_display_name("B站") == "bilibili"
        assert get_platform_display_name("b站") == "bilibili"
        assert get_platform_display_name("BILIBILI") == "bilibili"

    def test_douyin_aliases(self):
        """测试抖音别名"""
        from nonebot_plugin_parser.matchers.filter import get_platform_display_name

        assert get_platform_display_name("douyin") == "douyin"
        assert get_platform_display_name("抖音") == "douyin"

    def test_weibo_aliases(self):
        """测试微博别名"""
        from nonebot_plugin_parser.matchers.filter import get_platform_display_name

        assert get_platform_display_name("weibo") == "weibo"
        assert get_platform_display_name("微博") == "weibo"


class _MockSession:
    def __init__(self):
        self.scope = "QQ"
        self.scene_path = "123456"

    @property
    def scene(self):
        class MockScene:
            is_private = False

        return MockScene()


class TestDisablePlatformLogic:
    """测试禁用平台逻辑"""

    def setup_method(self):
        """每个测试前清空数据"""
        from nonebot_plugin_parser.matchers.filter import _DISABLED_PLATFORMS_DICT

        _DISABLED_PLATFORMS_DICT.clear()

    def teardown_method(self):
        """每个测试后清空数据"""
        from nonebot_plugin_parser.matchers.filter import _DISABLED_PLATFORMS_DICT

        _DISABLED_PLATFORMS_DICT.clear()

    def test_disable_bilibili(self):
        """测试禁用 bilibili(与 disable_parser 相同的状态变更路径)"""
        from nonebot_plugin_parser.matchers.filter import (
            _DISABLED_PLATFORMS_DICT,
            get_group_key,
            is_platform_enabled,
            check_platform_available,
            get_platform_display_name,
        )

        session = _MockSession()
        group_key = get_group_key(session)

        # 模拟命令参数 "bilibili"
        standard_name = get_platform_display_name("bilibili")
        assert standard_name == "bilibili"
        assert check_platform_available(standard_name) is True

        # 执行禁用逻辑（与 disable_parser 相同）
        _DISABLED_PLATFORMS_DICT[group_key] = set()
        _DISABLED_PLATFORMS_DICT[group_key].add(standard_name)

        # 验证
        assert is_platform_enabled(session, "bilibili") is False
        assert "bilibili" in _DISABLED_PLATFORMS_DICT[group_key]

    def test_disable_with_chinese_alias(self):
        """测试使用中文别名禁用"""
        from nonebot_plugin_parser.matchers.filter import (
            _DISABLED_PLATFORMS_DICT,
            get_group_key,
            is_platform_enabled,
            get_platform_display_name,
        )

        session = _MockSession()
        group_key = get_group_key(session)

        # 使用中文别名
        standard_name = get_platform_display_name("B站")
        assert standard_name == "bilibili"

        # 执行禁用
        _DISABLED_PLATFORMS_DICT[group_key] = set()
        _DISABLED_PLATFORMS_DICT[group_key].add(standard_name)

        # 验证
        assert is_platform_enabled(session, "bilibili") is False
