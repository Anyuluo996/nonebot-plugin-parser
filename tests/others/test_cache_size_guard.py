"""cache_dir 容量守卫（F06b）。

cache_dir 此前只增不减：每天 01:00 清一次之外没有上限（api_media 反而有 2GB 配额）。
``parser_cache_max_size_mb`` 默认 0 = 关闭；开启后每小时检查，总量超上限时按 mtime
从旧到新淘汰到上限的 90%，10 分钟内的新文件不动，淘汰前先清结果缓存。

nonebot_plugin_parser.* 的 import 放测试函数内部。
"""

import os
import time

_KB = 1024


def _file(path, size: int, age_seconds: float):
    path.write_bytes(b"\0" * size)
    stamp = time.time() - age_seconds
    os.utime(path, (stamp, stamp))
    return path


def _env(monkeypatch, tmp_path, limit_mb: int):
    from nonebot_plugin_parser.config import Config, pconfig

    monkeypatch.setattr(Config, "cache_dir", property(lambda self: tmp_path))
    monkeypatch.setattr(pconfig, "parser_cache_max_size_mb", limit_mb)


def _names(tmp_path):
    return sorted(p.name for p in tmp_path.iterdir())


async def test_over_limit_evicts_oldest_down_to_90_percent(monkeypatch, tmp_path):
    """T-F06-2：超上限 → 只淘汰最旧的，淘汰到 90% 即停；新文件保留。"""
    import nonebot_plugin_parser as plugin

    _env(monkeypatch, tmp_path, limit_mb=1)
    old = _file(tmp_path / "old.bin", 400 * _KB, 5 * 3600)
    _file(tmp_path / "mid.bin", 400 * _KB, 3 * 3600)
    _file(tmp_path / "new.bin", 400 * _KB, 3600)
    _file(tmp_path / "fresh.bin", 3 * 1024 * _KB, 60)
    clears: list[bool] = []
    monkeypatch.setattr(plugin, "clear_result_cache", lambda: clears.append(old.exists()))

    await plugin.cache_size_guard()

    # 可淘汰总量 1.2MB > 1MB；淘汰 old 后 0.8MB <= 0.9MB 即停
    assert _names(tmp_path) == ["fresh.bin", "mid.bin", "new.bin"]
    assert clears == [True], "淘汰前必须先清结果缓存，且那一刻文件还在"


async def test_under_limit_deletes_nothing(monkeypatch, tmp_path):
    """T-F06-2：未超上限不删任何文件，也不碰结果缓存。"""
    import nonebot_plugin_parser as plugin

    _env(monkeypatch, tmp_path, limit_mb=20)
    _file(tmp_path / "a.bin", 100 * _KB, 3600)
    clears: list[int] = []
    monkeypatch.setattr(plugin, "clear_result_cache", lambda: clears.append(1))

    await plugin.cache_size_guard()

    assert _names(tmp_path) == ["a.bin"]
    assert clears == []


async def test_zero_limit_disables_guard(monkeypatch, tmp_path):
    """T-F06-4：上限为 0（默认）→ 无任何删除，零行为变化。"""
    import nonebot_plugin_parser as plugin

    _env(monkeypatch, tmp_path, limit_mb=0)
    _file(tmp_path / "big.bin", 4 * 1024 * _KB, 5 * 3600)

    await plugin.cache_size_guard()

    assert _names(tmp_path) == ["big.bin"]


async def test_fresh_files_are_never_evicted(monkeypatch, tmp_path):
    """T-F06-3：10 分钟宽限期内的文件不删 —— 超出的全是新文件时宁可不动。"""
    import nonebot_plugin_parser as plugin

    _env(monkeypatch, tmp_path, limit_mb=1)
    _file(tmp_path / "fresh.bin", 3 * 1024 * _KB, 60)
    clears: list[int] = []
    monkeypatch.setattr(plugin, "clear_result_cache", lambda: clears.append(1))

    await plugin.cache_size_guard()

    assert _names(tmp_path) == ["fresh.bin"]
    assert clears == []


async def test_guard_is_noop_without_cache_dir(monkeypatch, tmp_path):
    """首次启动 cache_dir 还不存在：不抛、不每小时报一次错。"""
    import nonebot_plugin_parser as plugin
    from nonebot_plugin_parser.config import Config

    monkeypatch.setattr(Config, "cache_dir", property(lambda self: tmp_path / "missing"))
    monkeypatch.setattr("nonebot_plugin_parser.config.pconfig.parser_cache_max_size_mb", 50)

    await plugin.cache_size_guard()  # 不抛即通过


def test_guard_job_is_registered_hourly():
    """容量守卫是每小时一次的 interval job，与每日 01:00 的全量清理并存。"""
    import nonebot_plugin_parser as plugin

    jobs = {job.id: job for job in plugin.scheduler.get_jobs()}
    assert "parser-cache-size-guard" in jobs
    assert jobs["parser-cache-size-guard"].trigger.interval.total_seconds() == 3600
    assert "parser-clean-local-cache" in jobs, "每日全量清理保持不变"
