"""``private_authorized`` 的现行语义（钉住现状）。

``SUPERUSER | Permission(私聊 + 授权)`` 是 any 语义：SUPERUSER 在群聊同样放行，并不
强制私聊。这是有意保留的现状（凭据命令的二维码会发进群，谁先扫谁登录）。本文件把
现状写成断言 —— 谁改了语义、或把 docstring 改回与行为相反的说法，都会在这里暴露。
"""

from types import SimpleNamespace

import pytest

_SUPERUSER = "10001"
_AUTHORIZED = "20002"
_STRANGER = "30003"
_ITEM = "bilibili_login"


class _FakeEvent:
    def __init__(self, user_id: str):
        self._user_id = user_id

    def get_user_id(self) -> str:
        return self._user_id


class _FakeBot:
    """SUPERUSER checker 要 bot.config.superusers 与 adapter 名。"""

    config = SimpleNamespace(superusers={_SUPERUSER})

    class adapter:
        @staticmethod
        def get_name() -> str:
            return "Test"


def _session(user_id: str, *, private: bool):
    class _Scene:
        is_private = private

    class _User:
        id = user_id

    class _Session:
        scene = _Scene()
        user = _User()

    return _Session()


async def _decide(permission, session) -> bool:
    """按 NoneBot 的 any 语义逐个跑 checker，只喂它声明的依赖。"""
    for checker in permission.checkers:
        kwargs = {}
        for param in checker.params:
            name = param.name
            if name == "bot":
                kwargs["bot"] = _FakeBot()
            elif name == "event":
                user = getattr(session, "user", None)
                kwargs["event"] = _FakeEvent(getattr(user, "id", ""))
            elif name in ("session", "sess"):
                kwargs[name] = session
            else:
                raise AssertionError(f"未预期的 checker 依赖: {name}")
        if await checker.call(**kwargs):
            return True
    return False


@pytest.fixture
def auth_mod(monkeypatch):
    from nonebot_plugin_parser.matchers import auth

    # 只验证 private_authorized 的组合逻辑；is_authorized 自身的判定链另有测试
    monkeypatch.setattr(auth, "is_authorized", lambda user_id, item, session: user_id == _AUTHORIZED and item == _ITEM)
    return auth


@pytest.mark.parametrize(
    ("who", "private", "expected"),
    [
        (_SUPERUSER, False, True),  # T-F09-1：现状 —— SUPERUSER 群聊放行
        (_SUPERUSER, True, True),  # T-F09-2
        (_AUTHORIZED, True, True),  # T-F09-3
        (_AUTHORIZED, False, False),  # T-F09-4
        (_STRANGER, True, False),  # T-F09-5
        (_STRANGER, False, False),
    ],
    ids=[
        "superuser-group",
        "superuser-private",
        "authorized-private",
        "authorized-group",
        "stranger-private",
        "stranger-group",
    ],
)
async def test_private_authorized_current_semantics(auth_mod, who, private, expected):
    permission = auth_mod.private_authorized(_ITEM)
    assert await _decide(permission, _session(who, private=private)) is expected


async def test_private_authorized_requires_scene_and_user(auth_mod):
    """拿不到 scene / user 的会话一律拒绝（通用 checker 的防御分支）。"""
    permission = auth_mod.private_authorized(_ITEM)

    class _NoScene:
        user = type("U", (), {"id": _AUTHORIZED})()

    class _NoUser:
        scene = type("S", (), {"is_private": True})()

    assert await _decide(permission, _NoScene()) is False
    assert await _decide(permission, _NoUser()) is False


def test_docstring_matches_behavior(auth_mod):
    """docstring 不得再写成与行为相反的「群聊一律拒绝」。"""
    doc = auth_mod.private_authorized.__doc__ or ""
    assert "群聊一律拒绝" not in doc
    assert "SUPERUSER" in doc, "应写明 SUPERUSER 在群聊同样放行"
    assert "群聊" in doc
