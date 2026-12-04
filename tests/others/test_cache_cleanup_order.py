"""缓存目录每日清理的顺序与边界。

背景（2026-12 审计）：``clean_plugin_cache`` 先删文件、后 ``clear_result_cache()``，
窗口内命中结果缓存的请求会引用已删除的文件；注释还把每天 01:00 的 job 写成「每小时」。
"""

import os
import time
import inspect


def _make_old(path, age_seconds=3600):
    path.write_bytes(b"x")
    stamp = time.time() - age_seconds
    os.utime(path, (stamp, stamp))


async def test_cleanup_order(monkeypatch, tmp_path):
    """必须先清结果缓存再删文件：清缓存的时刻，待删文件必须还在。"""
    import nonebot_plugin_parser as plugin
    from nonebot_plugin_parser.config import Config

    old_file = tmp_path / "old.bin"
    _make_old(old_file)
    fresh_file = tmp_path / "fresh.bin"
    fresh_file.write_bytes(b"x")

    monkeypatch.setattr(Config, "cache_dir", property(lambda self: tmp_path))
    events: list[tuple[str, bool]] = []
    monkeypatch.setattr(plugin, "clear_result_cache", lambda: events.append(("clear", old_file.exists())))

    await plugin.clean_plugin_cache()

    assert events == [("clear", True)], "结果缓存必须在文件删除之前清掉"
    assert not old_file.exists(), "超过宽限期的文件应被删除"
    assert fresh_file.exists(), "宽限期内的文件留给下一轮"


async def test_result_cache_cleared_even_without_files(monkeypatch, tmp_path):
    """没有可删文件时结果缓存照样清（每天一次的兜底清理不依赖文件删除结果）。"""
    import nonebot_plugin_parser as plugin
    from nonebot_plugin_parser.config import Config

    monkeypatch.setattr(Config, "cache_dir", property(lambda self: tmp_path))
    calls: list[int] = []
    monkeypatch.setattr(plugin, "clear_result_cache", lambda: calls.append(1))

    await plugin.clean_plugin_cache()

    assert calls == [1]


async def test_cleanup_survives_missing_cache_dir(monkeypatch, tmp_path):
    """cache_dir 不存在（首次启动）不应抛出，也不应影响结果缓存清理。"""
    import nonebot_plugin_parser as plugin
    from nonebot_plugin_parser.config import Config

    monkeypatch.setattr(Config, "cache_dir", property(lambda self: tmp_path / "missing"))
    calls: list[int] = []
    monkeypatch.setattr(plugin, "clear_result_cache", lambda: calls.append(1))

    await plugin.clean_plugin_cache()  # 不抛即通过

    assert calls == [1]


def test_cron_schedule_is_daily():
    """job 是每天 01:00 —— 注释与调度不能再各说各话。"""
    import nonebot_plugin_parser as plugin

    source = inspect.getsource(plugin.clean_plugin_cache)
    assert "每小时跑" not in source, "job 是每天 01:00，不是每小时"
    job = next((j for j in plugin.scheduler.get_jobs() if j.id == "parser-clean-local-cache"), None)
    assert job is not None, "清理 job 未注册"
    trigger = str(job.trigger)
    assert "hour='1'" in trigger
    assert "minute='0'" in trigger
