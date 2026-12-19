# 第三方声明（Third-Party Notices）

本仓库整体按 MIT 许可发布（见根目录 [`LICENSE`](LICENSE)）。本文件列出仓库内已知的、源自第三方项目的代码与资产。除特别注明外，来源信息均以仓库内文件头部的自我声明为准；未在文件内注明的如实标注「未在文件内声明」。上游项目的许可描述以其各自仓库当时公开的 LICENSE 为准。本文件仅作事实说明，不构成法律意见。

## 代码

### GPL-3.0 来源代码

- `src/nonebot_plugin_parser/parsers/douyin/_abogus.py`
  - 文件头声明：原始代码来自 [JoeanAmier/TikTokDownloader](https://github.com/JoeanAmier/TikTokDownloader)，以 **GNU General Public License v3.0** 许可发布；后经 [Evil0ctal/Douyin_TikTok_Download_API](https://github.com/Evil0ctal/Douyin_TikTok_Download_API)（该项目为 Apache License 2.0）修改进入本仓库。文件内另注明「代码参考」[Johnserf-Seed/f2](https://github.com/Johnserf-Seed/f2) 的同名实现。
  - 该文件随本包分发。GPL-3.0 全文见 [`LICENSES/GPL-3.0.txt`](LICENSES/GPL-3.0.txt)（逐字取自 <https://www.gnu.org/licenses/gpl-3.0.txt>）。

### Apache-2.0 来源代码

- `src/nonebot_plugin_parser/parsers/douyin/websign.py`
  - 文件头声明：改编自 [Evil0ctal/Douyin_TikTok_Download_API](https://github.com/Evil0ctal/Douyin_TikTok_Download_API) 的 `src/dtk/signing/native/websign.py`（文件头注明 Apache License 2.0）。
- `src/nonebot_plugin_parser/parsers/tieba/models.py`
  - 文件头声明：参考 [lumina37/aiotieba](https://github.com/lumina37/aiotieba) 的 get_posts `_classdef.py`（指定 commit，精简优化版）。许可未在文件内声明；上游项目公开标注为 Apache-2.0。
  - 同目录的 `PbPageReqIdl.desc` / `PbPageResIdl.desc` 为配套的 protobuf 描述文件，仓库内未单独注明其来源与许可。

### 移植 / 适配自 nonebot-plugin-parser-lite 的代码

以下文件在文件头注明「移植 / 适配自」[sokoko-org/nonebot-plugin-parser-lite](https://github.com/sokoko-org/nonebot-plugin-parser-lite)（上游公开标注为 MIT）：

- `src/nonebot_plugin_parser/parsers/buff/__init__.py`
- `src/nonebot_plugin_parser/parsers/coolapk/__init__.py`
- `src/nonebot_plugin_parser/parsers/duitang/__init__.py`
- `src/nonebot_plugin_parser/parsers/heybox/__init__.py`、`heybox/model.py`、`heybox/encrypt.py`
- `src/nonebot_plugin_parser/parsers/hupu/__init__.py`
- `src/nonebot_plugin_parser/parsers/illu/__init__.py`、`illu/encrypt.py`
- `src/nonebot_plugin_parser/parsers/lofter/__init__.py`
- `src/nonebot_plugin_parser/parsers/qsmusic/__init__.py`
- `src/nonebot_plugin_parser/parsers/tieba/__init__.py`、`tieba/utils.py`
- `src/nonebot_plugin_parser/parsers/zhihu/util.py`
- `src/nonebot_plugin_parser/parsers/_format.py`

其中需要单独说明的：

- `src/nonebot_plugin_parser/parsers/zhihu/sign.py`：文件头声明「移植自 sokoko-org/nonebot-plugin-parser-lite，原作者移植自 [zly2006/zhihu-plus-plus](https://github.com/zly2006/zhihu-plus-plus)」；该最初上游公开标注为 AGPL-3.0。
- `heybox/*`：文件头声明参考 [zhiyu1998/rconsole-plugin](https://github.com/zhiyu1998/rconsole-plugin) 的 nonce 算法（该上游公开标注为 Mulan PSL v2），为方案层面的参考。
- `illu/encrypt.py`：文件头声明「原作者感谢焦化葱葱等逆向贡献者」。

### 移植自 nonebot-plugin-parser-suan 的代码

- `src/nonebot_plugin_parser/parsers/x/__init__.py`：文件头声明「移植自 nonebot-plugin-parser-suan（其参考 nonebot-plugin-parser-lite）」。
- `src/nonebot_plugin_parser/parsers/x/model.py`：文件头声明与 nonebot-plugin-parser-lite 的 `x/model.py` 对齐（含修订差异）。
- parser-suan 上游仓库现已不可查，其许可未在文件内声明。

## 资产

- `src/nonebot_plugin_parser/renders/resources/SourceHanSansSC-Subset.otf`：默认渲染字体。Adobe [Source Han Sans SC](https://github.com/adobe-fonts/source-han-sans)（思源黑体）Regular 的子集，按 SIL Open Font License 1.1 分发，许可见同目录 `OFL.txt`；子集化属修改版，字体内嵌的菜单名已改为 Parsans SC 以避开保留字体名称。（此前使用、无许可说明的汉仪字体已移除。）
- `src/nonebot_plugin_parser/renders/resources/NotoColorEmoji-COLRv1.ttf`：内置 emoji 字体。Google [Noto Color Emoji](https://github.com/googlefonts/noto-emoji) 的 COLRv1 矢量版（上游 `2D/fonts/Noto-COLRv1.ttf`，取自 tag `v2026-09-24-unicode18_0`，Version 2.057），原样分发未作修改（SHA-256 `b8e25ea68db82f9e4d0aee921f4420be2be39887bd5c893a2ad98710531f9d0c`），按 SIL Open Font License 1.1 分发，许可见同目录 `OFL-NotoColorEmoji.txt`。
- `src/nonebot_plugin_parser/renders/resources/` 下的 `*.png`（平台图标、头像占位图、播放按钮）：仓库内未注明来源与许可。
- `audio_sources/`：抖音平台内容的媒体样本（`MANIFEST.md` 内注明来源视频与作者），仅作测试固定样本，不随 wheel 分发；许可未在仓库内声明。

## 说明

- 上列各文件遵循其各自来源项目的许可；本项目的 MIT 许可（`LICENSE`）适用于仓库内其余部分。不同许可并存不代表相互兼容，分发时的具体义务以各许可条文为准。
- 若发现本文件遗漏或有误，欢迎提 issue 指正。
