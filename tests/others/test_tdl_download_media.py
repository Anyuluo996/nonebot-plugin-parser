"""``tdl.download_media`` 的单元覆盖（F17：核心触发路径的测试进 CI）。

Telegram 媒体下载是核心触发路径上唯一还没有任何单元层执行的函数（方案 §1 基线
0/37）。``tdl dl`` 子进程与可用性探测全部打桩：桩按命令里 ``-d`` 指定的临时目录造
文件，模拟一次下载的产物（相册 = 多个文件）。不依赖本机有 tdl、不联网。

nonebot_plugin_parser.* 的 import 放测试函数内部。
"""

from pathlib import Path

import pytest

_URL = "https://t.me/somechannel/123"


async def _stub_tdl(monkeypatch, *, files: dict[str, bytes], rc: int = 0, err: str = "", available: bool = True):
    """桩掉 tdl 可用性探测、基础参数与子进程；返回观测字典（记录最近一次命令）。"""
    from nonebot_plugin_parser.download import tdl

    seen: dict = {}

    async def _run(cmd: list[str], timeout: float = 300.0) -> tuple[int, str, str]:
        seen["cmd"] = cmd
        seen["timeout"] = timeout
        dest = Path(cmd[cmd.index("-d") + 1])
        for name, data in files.items():
            target = dest / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        return rc, "", err

    monkeypatch.setattr(tdl, "is_tdl_available", lambda: available)
    monkeypatch.setattr(tdl, "_build_base_args", lambda: ["tdl", "-n", "test-ns"])
    monkeypatch.setattr(tdl, "_run", _run)
    return seen


async def test_tdl_unavailable_raises(monkeypatch, tmp_path):
    from nonebot_plugin_parser.download import tdl
    from nonebot_plugin_parser.exception import ParseException

    seen = await _stub_tdl(monkeypatch, files={}, available=False)

    with pytest.raises(ParseException, match="tdl 不可用"):
        await tdl.download_media(_URL, dest_dir=tmp_path)
    assert seen == {}, "不可用时不应拉起子进程"


@pytest.mark.parametrize(
    ("files", "rc", "err", "message"),
    [
        ({}, 2, "FATAL login required", r"tdl dl 失败 \(exit 2\): FATAL login required"),
        ({}, 0, "", "tdl dl 完成但未下载到任何文件"),
    ],
    ids=["子进程失败", "零产物"],
)
async def test_download_failures(monkeypatch, tmp_path, files, rc, err, message):
    from nonebot_plugin_parser.download import tdl
    from nonebot_plugin_parser.exception import ParseException

    await _stub_tdl(monkeypatch, files=files, rc=rc, err=err)

    with pytest.raises(ParseException, match=message):
        await tdl.download_media(_URL, dest_dir=tmp_path)


async def test_album_download_moves_all_files_with_stable_names(monkeypatch, tmp_path):
    """相册（--group 聚合）的多个文件全部移入 dest_dir；文件名按源名哈希，重复下载复用。"""
    from nonebot_plugin_parser.download import tdl

    seen = await _stub_tdl(monkeypatch, files={"video.mp4": b"v" * 10, "photo.jpg": b"p" * 20})

    moved = await tdl.download_media(_URL, dest_dir=tmp_path / "cache", timeout=42)

    cmd = seen["cmd"]
    assert cmd[:4] == ["tdl", "-n", "test-ns", "dl"], "基础参数之后紧跟 dl 子命令"
    assert cmd[cmd.index("-u") + 1] == _URL
    assert "--group" in cmd, "相册要聚合下载"
    assert seen["timeout"] == 42
    assert sorted(p.suffix for p in moved) == [".jpg", ".mp4"]
    assert all(p.parent == tmp_path / "cache" for p in moved), "dest_dir 不存在时自动创建"
    assert sorted(p.stat().st_size for p in moved) == [10, 20]

    # 同一链接再下一次：文件名稳定 → 同名同大小直接复用，不重复落盘
    again = await tdl.download_media(_URL, dest_dir=tmp_path / "cache")
    assert sorted(again) == sorted(moved), "同一链接再下一次命中同名文件"
    assert len(list((tmp_path / "cache").iterdir())) == 2


async def test_target_filename_reuses_cached_and_suffixes_conflict(monkeypatch, tmp_path):
    """指定 target_filename：同名同大小复用已缓存文件；同名不同大小追加序号，不覆盖。"""
    from nonebot_plugin_parser.download import tdl

    (tmp_path / "media.mp4").write_bytes(b"x" * 5)  # 与本次下载同大小 → 复用
    (tmp_path / "media.txt").write_bytes(b"y" * 3)  # 与本次下载（9 字节）不同 → media_1.txt
    await _stub_tdl(monkeypatch, files={"a.mp4": b"a" * 5, "b.txt": b"b" * 9})

    moved = await tdl.download_media(_URL, dest_dir=tmp_path, target_filename="media")

    assert sorted(p.name for p in moved) == ["media.mp4", "media_1.txt"]
    assert (tmp_path / "media.txt").read_bytes() == b"y" * 3, "内容不同的旧文件不被覆盖"
    assert (tmp_path / "media_1.txt").read_bytes() == b"b" * 9
    assert (tmp_path / "media.mp4").read_bytes() == b"x" * 5, "复用的是已缓存的那份"


async def test_hashed_name_conflict_gets_suffix(monkeypatch, tmp_path):
    """哈希文件名撞上大小不同的旧文件（同一链接内容变化）：追加序号，旧文件保留。"""
    from nonebot_plugin_parser.utils import generate_file_name
    from nonebot_plugin_parser.download import tdl

    cached = tmp_path / generate_file_name("clip.mp4", ".mp4")
    cached.write_bytes(b"old")
    await _stub_tdl(monkeypatch, files={"clip.mp4": b"n" * 7})

    moved = await tdl.download_media(_URL, dest_dir=tmp_path)

    assert [p.name for p in moved] == ["clip_1.mp4"]
    assert cached.read_bytes() == b"old", "大小不同的旧文件不被覆盖"
    assert (tmp_path / "clip_1.mp4").read_bytes() == b"n" * 7
