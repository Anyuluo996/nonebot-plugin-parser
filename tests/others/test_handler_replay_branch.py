"""parser_handler 的跨机重放分支与失败分类（T-F13-1 / T-F13-2；F13 钩子化重构的保护网）。

跨机结果缓存命中后由 handler 直接发送重放产物，三种结局必须逐分支不变：

- 全部发出：不回源；聊天行置 succeeded（cache_hit），done 表情；
- 零发出（发送异常 / 合并转发降级全部失败）：清场（删已物化的媒体目录 + 清行上的
  staged 清单）恰好一次，然后回源解析，走正常终态；
- 部分发出后失败：记 failure_store + 行置 failed(send_error) + fail 表情；不回源、不重发。

解析段的分类（超时 / 普通异常）同样钉住：error_kind、failure_store 里的文案、表情、
异常照常上抛。

走真实的 ``_send_message_list``（sent_flag 语义）与真实的 api.chat / api.store
（DB 隔离进 tmp），只桩协议端 send 与 ``rcache_link`` 的两端。
nonebot_plugin_parser.* 的 import 放测试函数内部。
"""

import re
import asyncio
from typing import Any

import pytest

_TEXT = "https://www.bilibili.com/video/BV1xx411c7mD"
_MATCHED = "bilibili.com/video/BV1xx411c7mD"  # sr.searched.group(0)：failure_store 的记录键


class _Scene:
    is_private = False


class _User:
    id = "88888"


class _Session:
    scene = _Scene()
    scope = "qq"
    scene_path = "replay-branch-group"
    user = _User()


class _OkMessage:
    async def send(self):
        return None


class _StubRenderer:
    async def render_messages(self, result):
        yield _OkMessage()


async def _env(monkeypatch, tmp_path):
    """端到端环境；返回观测字典。

    协议端 send 的行为由三个计数控制：先放行 ``ok_sends`` 次；随后若 ``protocol_down``
    （清场桩会把它翻回 False，使回源后的发送成功）或 ``failing_sends > 0`` 则失败并递减。
    """
    from nonebot_plugin_alconna.uniseg import UniMessage

    from nonebot_plugin_parser import matchers as matchers_mod
    from nonebot_plugin_parser.api import chat, media, store
    from nonebot_plugin_parser.parsers import Author, Platform, ParseResult

    monkeypatch.setattr(store, "_DB_PATH", tmp_path / "chat_tasks.db")
    monkeypatch.setattr(chat, "_recording_enabled", True)
    await store.init_db()

    seen: dict[str, Any] = {
        "parses": 0,
        "failures": [],
        "reactions": [],
        "cleanups": [],
        "replay": None,
        "probe_error": None,
        "replay_task_id": None,
        "ok_sends": 0,
        "protocol_down": False,
        "failing_sends": 0,
    }

    class _FakeParser:
        platform = Platform(name="bilibili", display_name="哔哩哔哩")

    async def _fake_parse(*_args):
        seen["parses"] += 1
        return ParseResult(
            platform=Platform(name="bilibili", display_name="哔哩哔哩"),
            author=Author(name="a"),
            title="t",
            url="https://example.com",
            contents=[],
            graphics=[],
        )

    async def _fake_try_replay(raw_url, chat_task_id, profile=()):
        seen["replay_task_id"] = chat_task_id
        if seen["probe_error"] is not None:
            raise seen["probe_error"]
        return seen["replay"]

    async def _fake_send(self, *args, **kwargs):
        if seen["ok_sends"] > 0:
            seen["ok_sends"] -= 1
            return None
        if seen["protocol_down"] or seen["failing_sends"] > 0:
            seen["failing_sends"] -= 1
            raise RuntimeError("protocol down")
        return None

    async def _reaction(_event, emoji):
        seen["reactions"].append(emoji)

    async def _remove_task_dir(task_id):
        seen["cleanups"].append(("media_dir", task_id))
        seen["protocol_down"] = False  # 清场之后回源，协议端恢复

    async def _update_staged(task_id, staged_files, staged_bytes):
        seen["cleanups"].append(("staged", task_id, staged_files, staged_bytes))

    async def _no_seed(*_args, **_kwargs):
        return None

    monkeypatch.setattr(matchers_mod, "get_parser", lambda keyword: _FakeParser())
    monkeypatch.setattr(matchers_mod, "parse_with_retry", _fake_parse)
    monkeypatch.setattr(matchers_mod, "get_renderer", lambda name: _StubRenderer())
    monkeypatch.setattr(matchers_mod, "record_failure", lambda **kw: seen["failures"].append(kw))
    monkeypatch.setattr(matchers_mod, "_SEND_RETRY_DELAY", 0)
    monkeypatch.setattr("nonebot_plugin_parser.helper.UniHelper.message_reaction", _reaction)
    monkeypatch.setattr("nonebot_plugin_parser.matchers.rcache_link.try_replay", _fake_try_replay)
    monkeypatch.setattr("nonebot_plugin_parser.matchers.rcache_link.seed_from_result", _no_seed)
    monkeypatch.setattr(UniMessage, "send", _fake_send)
    monkeypatch.setattr(media, "remove_task_dir", _remove_task_dir)
    monkeypatch.setattr(store, "update_staged", _update_staged)
    return matchers_mod, seen


async def _run(matchers_mod):
    from nonebot.matcher import current_event

    from nonebot_plugin_parser.matchers import parser_handler
    from nonebot_plugin_parser.matchers.rule import SearchResult

    sr = SearchResult(
        text=_TEXT,
        keyword="bilibili",
        searched=re.search(r"bilibili\.com/video/(BV[ A-Za-z0-9]+)", _TEXT),
    )
    token = current_event.set(object())
    try:
        await parser_handler(sr, _Session(), {})
    finally:
        current_event.reset(token)


async def _only_row():
    """断言库里恰好一条聊天行并返回完整行（含 cache_hit 列）。"""
    from nonebot_plugin_parser.api import store

    total, rows = await store.list_tasks(10, 0)
    assert total == 1, f"应恰好 1 条任务行, 实际 {total}"
    return await store.get_task(rows[0]["task_id"])


def _single(text: str):
    from nonebot_plugin_alconna.uniseg import Text, UniMessage

    return UniMessage([Text(text)])


def _forward():
    from nonebot_plugin_alconna.uniseg import Text, UniMessage

    from nonebot_plugin_parser.helper import UniHelper

    return UniMessage([UniHelper.construct_forward_message([Text("n1"), Text("n2")], user_id="1")])


@pytest.fixture
def clean_caches():
    from nonebot_plugin_parser import matchers as matchers_mod

    matchers_mod.clear_result_cache()
    matchers_mod._INFLIGHT.clear()
    yield
    matchers_mod.clear_result_cache()
    matchers_mod._INFLIGHT.clear()


# ── T-F13-1：重放零发出 → 清场并回源解析 ──────────────────────────────


@pytest.mark.parametrize("shape", ["forward_all_nodes_fail", "single_node_raises"], ids=["降级全败", "单节点二次失败"])
async def test_replay_zero_send_cleans_up_then_reparses(clean_caches, monkeypatch, tmp_path, shape):
    """零发出的两种形态都走同一条路：清场恰好一次（先删目录再清清单）→ 回源解析 → 正常终态。"""
    matchers_mod, seen = await _env(monkeypatch, tmp_path)
    seen["replay"] = [_forward()] if shape == "forward_all_nodes_fail" else [_single("重放产物")]
    seen["protocol_down"] = True

    await _run(matchers_mod)

    task_id = seen["replay_task_id"]
    assert task_id, "聊天行已建（重放以它为物化目录）"
    assert seen["cleanups"] == [("media_dir", task_id), ("staged", task_id, [], 0)]
    assert seen["parses"] == 1, "零发出后回源解析恰好一次"
    assert seen["failures"] == []
    assert seen["reactions"] == ["resolving", "done"]
    row = await _only_row()  # 回源复用同一聊天行，不另建
    assert row["task_id"] == task_id
    assert row["status"] == "succeeded", "回源成功"
    assert not row["cache_hit"]


# ── 重放的另外两种结局 ────────────────────────────────────────────────


async def test_replay_sent_without_reparsing(clean_caches, monkeypatch, tmp_path):
    """全部发出：不回源，聊天行 succeeded 且 cache_hit，done 表情。"""
    matchers_mod, seen = await _env(monkeypatch, tmp_path)
    seen["replay"] = [_single("重放产物"), _forward()]

    await _run(matchers_mod)

    assert seen["parses"] == 0
    assert seen["cleanups"] == []
    assert seen["failures"] == []
    assert seen["reactions"] == ["resolving", "done"]
    row = await _only_row()
    assert row["status"] == "succeeded"
    assert row["cache_hit"]


async def test_replay_partial_send_failure_is_final(clean_caches, monkeypatch, tmp_path):
    """部分发出后失败：记 failure_store + 行置 failed(send_error) + fail 表情；不回源、不重发。"""
    matchers_mod, seen = await _env(monkeypatch, tmp_path)
    seen["replay"] = [_single("第一条"), _single("第二条")]
    seen["ok_sends"] = 1  # 第一条发出
    seen["failing_sends"] = 2  # 第二条首次失败 + 重试再失败 → 上抛

    await _run(matchers_mod)

    assert seen["parses"] == 0, "已部分发出，重发会重复 —— 不回源"
    assert seen["cleanups"] == [], "媒体已用于已发出的消息，不清场"
    assert [f["url"] for f in seen["failures"]] == [_MATCHED]
    assert seen["failures"][0]["source_url"] == _TEXT, "重试定位用的链接取消息原文里的绝对 URL"
    assert seen["failures"][0]["error"].startswith("发送段 RuntimeError")
    assert seen["failures"][0]["platform"] == "bilibili"
    assert seen["reactions"] == ["resolving", "fail"]
    row = await _only_row()
    assert row["status"] == "failed"
    assert row["error_kind"] == "send_error"
    assert "发送段" in row["error"]


async def test_replay_probe_error_falls_back_to_parse(clean_caches, monkeypatch, tmp_path):
    """重放探测本身抛异常（import / 调用）：不影响聊天链路，照常回源。"""
    matchers_mod, seen = await _env(monkeypatch, tmp_path)
    seen["probe_error"] = ImportError("rcache_link import failed")

    await _run(matchers_mod)

    assert seen["parses"] == 1
    assert seen["cleanups"] == []
    assert (await _only_row())["status"] == "succeeded"


# ── T-F13-2：解析段失败的分类 ────────────────────────────────────────


@pytest.mark.parametrize("kind", ["timeout", "parse_error"])
async def test_parse_failure_classification(clean_caches, monkeypatch, tmp_path, kind):
    """超时与普通异常各记各的 error_kind 与文案，fail 表情，异常照常上抛（供 L2 兜底）。"""
    from nonebot_plugin_parser.config import pconfig
    from nonebot_plugin_parser.exception import ParseException

    matchers_mod, seen = await _env(monkeypatch, tmp_path)
    seen["replay"] = None

    async def _boom(*_args):
        if kind == "timeout":
            raise asyncio.TimeoutError()
        raise ParseException("upstream boom")

    monkeypatch.setattr(matchers_mod, "parse_with_retry", _boom)

    with pytest.raises(asyncio.TimeoutError if kind == "timeout" else ParseException):
        await _run(matchers_mod)

    expected_msg = f"解析超时（>{pconfig.parse_timeout}s）" if kind == "timeout" else "ParseException: upstream boom"
    assert [f["error"] for f in seen["failures"]] == [expected_msg]
    assert seen["failures"][0]["url"] == _MATCHED
    assert seen["reactions"] == ["resolving", "fail"]
    row = await _only_row()
    assert row["status"] == "failed"
    assert row["error_kind"] == kind
    assert row["error"] == expected_msg
    assert not matchers_mod._INFLIGHT, "失败路径领头条目由 finally 摘除"
