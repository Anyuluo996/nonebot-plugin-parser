"""媒体配额按 inode 计费（F05）。

跨机缓存命中把同一批文件硬链接进新的任务目录，旧口径按逻辑字节逐文件累计，
每次命中都全额计费，热门链接反复命中会吃穿配额。新口径按 ``(st_dev, st_ino)``
去重：硬链复用只递增链接数不重复计费，最后一个链接删除时才扣账；
``st_ino == 0`` 的文件系统退回每次都计费。对应 T-F05-1 ~ T-F05-6。

单例账目隔离：MEDIA_ROOT 指向 tmp，用例结束把单例账目按真实目录 rebuild 归还，
防连累同 worker 后续用例（xdist）。
"""

import os
from types import SimpleNamespace

import pytest


@pytest.fixture
def quota_env(tmp_path, monkeypatch):
    from nonebot_plugin_parser.api import media

    real_root = media.MEDIA_ROOT
    monkeypatch.setattr(media, "MEDIA_ROOT", tmp_path / "api_media")
    media.quota.rebuild()  # 空目录 → 账目归零（含 inode 表）
    yield media
    # 归还：单例是进程级状态，按真实目录重建，防污染同 worker 的后续用例
    monkeypatch.setattr(media, "MEDIA_ROOT", real_root)
    media.quota.rebuild()


def _hardlink_ok(tmp_path) -> bool:
    a = tmp_path / "hl-probe-a"
    b = tmp_path / "hl-probe-b"
    a.write_bytes(b"1")
    try:
        os.link(a, b)
    except OSError:
        return False
    return True


def _src(tmp_path, size: int = 4096):
    src = tmp_path / "media-source.bin"
    src.write_bytes(b"x" * size)
    return src


async def test_hardlink_dedupe_bills_once(quota_env, tmp_path):
    """T-F05-1：同一源文件硬链转存到两个任务目录，quota.used 只增加一次。"""
    if not _hardlink_ok(tmp_path):
        pytest.skip("文件系统不支持硬链接，无法验证 inode 去重")
    media = quota_env
    src = _src(tmp_path)

    _, size = await media.stage_path(src, media.task_media_dir("task-a"))
    used_once = media.quota.used
    assert used_once == size

    await media.stage_path(src, media.task_media_dir("task-b"))
    assert media.quota.used == used_once, "硬链复用同一 inode 不重复计费"


async def test_unlink_dedupe_frees_on_last_link(quota_env, tmp_path):
    """T-F05-2：删掉其中一个目录 used 不变；删掉最后一个才下降。"""
    if not _hardlink_ok(tmp_path):
        pytest.skip("文件系统不支持硬链接，无法验证 inode 去重")
    media = quota_env
    src = _src(tmp_path)
    await media.stage_path(src, media.task_media_dir("task-a"))
    await media.stage_path(src, media.task_media_dir("task-b"))
    billed = media.quota.used

    await media.remove_task_dir("task-a")
    assert media.quota.used == billed, "还有链接在，不扣账"
    assert (media.task_media_dir("task-a")).exists() is False

    await media.remove_task_dir("task-b")
    assert media.quota.used == 0, "最后一个链接删除才扣账"


async def test_rebuild_dedupes_by_inode(quota_env, tmp_path):
    """T-F05-3：两个目录硬链同一文件后 rebuild() 只计一次。"""
    if not _hardlink_ok(tmp_path):
        pytest.skip("文件系统不支持硬链接，无法验证 inode 去重")
    media = quota_env
    src = _src(tmp_path)
    size = src.stat().st_size
    await media.stage_path(src, media.task_media_dir("task-a"))
    await media.stage_path(src, media.task_media_dir("task-b"))

    assert media.quota.rebuild() == size, "重启重建同样按 inode 去重"


async def test_copy_fallback_bills_twice(quota_env, tmp_path, monkeypatch):
    """T-F05-4：os.link 失败走复制回退，副本是独立 inode，计两次。"""
    media = quota_env
    src = _src(tmp_path)
    size = src.stat().st_size

    def _no_link(*_args, **_kwargs):
        raise OSError("link disabled for test")

    monkeypatch.setattr(os, "link", _no_link)
    await media.stage_path(src, media.task_media_dir("task-a"))
    await media.stage_path(src, media.task_media_dir("task-b"))
    assert media.quota.used == 2 * size, "复制回退按真实磁盘占用全额计费"

    await media.remove_task_dir("task-a")
    assert media.quota.used == size


async def test_remove_task_dir_idempotent(quota_env, tmp_path):
    """T-F05-5：remove_task_dir 重复调用幂等，used 不为负。"""
    media = quota_env
    src = _src(tmp_path)
    await media.stage_path(src, media.task_media_dir("task-a"))
    await media.remove_task_dir("task-a")
    assert media.quota.used == 0

    await media.remove_task_dir("task-a")  # 目录已不存在：空转
    await media.remove_task_dir("never-existed")
    assert media.quota.used == 0, "重复释放不产生负账"


async def test_zero_ino_falls_back_to_per_link_billing(quota_env, tmp_path, monkeypatch):
    """T-F05-6：``st_ino == 0`` 的文件系统退回每次都计费。"""
    media = quota_env
    src = _src(tmp_path)
    size = src.stat().st_size

    # 在配额得知 inode 的入口把 st_ino 抹成 0。不 patch os.stat：Python 3.10 的 pathlib
    # 在导入时就绑定了 os.stat，运行期替换对 Path.stat() 不生效（3.12 起才生效）
    def _zero_ino(st):
        return SimpleNamespace(st_mode=st.st_mode, st_dev=st.st_dev, st_ino=0, st_size=st.st_size)

    real_link_or_copy_stat = media._link_or_copy_stat
    real_iter_file_stats = media._iter_file_stats

    def _link_then_zero_ino(src_path, dest):
        return _zero_ino(real_link_or_copy_stat(src_path, dest))

    def _iter_with_zero_ino(root):
        return [_zero_ino(st) for st in real_iter_file_stats(root)]

    monkeypatch.setattr(media, "_link_or_copy_stat", _link_then_zero_ino)
    monkeypatch.setattr(media, "_iter_file_stats", _iter_with_zero_ino)

    await media.stage_path(src, media.task_media_dir("task-a"))
    await media.stage_path(src, media.task_media_dir("task-b"))
    assert media.quota.used == 2 * size, "无法判重 → 每次都计费"
    assert media.quota.rebuild() == 2 * size, "重启重建同样逐文件计"

    await media.remove_task_dir("task-a")
    assert media.quota.used == size
    await media.remove_task_dir("task-b")
    assert media.quota.used == 0


async def test_stage_bytes_registered_for_unlink(quota_env, tmp_path):
    """stage_bytes 落盘的文件同样登记 inode：remove_task_dir 才能扣回（删除对称性）。"""
    media = quota_env
    data = b"y" * 1024
    await media.stage_bytes(data, media.task_media_dir("task-a"), ".bin")
    assert media.quota.used == len(data)

    await media.remove_task_dir("task-a")
    assert media.quota.used == 0


async def test_inodes_table_rebuilt_with_links(quota_env, tmp_path):
    """rebuild 重建链接数表：重启后删除任务目录仍按 inode 口径扣账。"""
    if not _hardlink_ok(tmp_path):
        pytest.skip("文件系统不支持硬链接，无法验证 inode 去重")
    media = quota_env
    src = _src(tmp_path)
    await media.stage_path(src, media.task_media_dir("task-a"))
    await media.stage_path(src, media.task_media_dir("task-b"))

    media.quota.rebuild()  # 模拟重启
    assert media.quota.used == src.stat().st_size

    await media.remove_task_dir("task-a")
    assert media.quota.used == src.stat().st_size, "仍有一个链接在"
    await media.remove_task_dir("task-b")
    assert media.quota.used == 0
