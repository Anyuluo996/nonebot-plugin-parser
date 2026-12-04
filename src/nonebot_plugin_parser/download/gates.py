"""下载层的子进程闸门。

tdl 与 yt-dlp 是两个互不导入的下载器，共用的闸门单独放这里，避免其中一个
为了拿信号量去导入另一个。
"""

import asyncio

# 外部下载器（tdl / yt-dlp）的并发上限。此前只有 HTTP 下载有 _DOWNLOAD_SEM，
# 多个任务叠加时会同时拉起数十个重进程。只在每次拉起进程 / 调起 download 时
# 占用，任何复合操作不得跨调用持有 —— 嵌套占坑会死锁（先例见
# parsers/base.py 对 _url_lock 的说明）。排队时间计入调用方的超时预算。
_EXTERNAL_DL_SEM = asyncio.Semaphore(2)
