<div align="center">
<a href="https://v2.nonebot.dev/store">
    <img src="https://raw.githubusercontent.com/fllesser/nonebot-plugin-template/refs/heads/resource/.docs/NoneBotPlugin.svg" width="310" alt="logo">
</a>

## ✨ [Nonebot2](https://github.com/nonebot/nonebot2) 链接分享自动解析插件 ✨

[![LICENSE](https://img.shields.io/github/license/fllesser/nonebot-plugin-parser.svg)](./LICENSE)
[![pypi](https://img.shields.io/pypi/v/nonebot-plugin-parser.svg)](https://pypi.python.org/pypi/nonebot-plugin-parser)
[![python](https://img.shields.io/badge/python-3.10|3.11|3.12|3.13|3.14-blue.svg)](https://python.org)
[![uv](https://img.shields.io/badge/package%20manager-uv-black?style=flat-square&logo=uv)](https://github.com/astral-sh/uv)
[![ruff](https://img.shields.io/badge/code%20style-ruff-black?style=flat-square&logo=ruff)](https://github.com/astral-sh/ruff)
<br/>
[![pre-commit](https://results.pre-commit.ci/badge/github/fllesser/nonebot-plugin-parser/master.svg)](https://results.pre-commit.ci/latest/github/fllesser/nonebot-plugin-parser/master)
[![codecov](https://codecov.io/gh/fllesser/nonebot-plugin-parser/graph/badge.svg?token=VCS8IHSO7U)](https://codecov.io/gh/fllesser/nonebot-plugin-parser)
[![qqgroup](https://img.shields.io/badge/QQ%E7%BE%A4-820082006-orange?style=flat-square)](https://qm.qq.com/q/y4T4CjHimc)

</div>

> [!IMPORTANT] 
> **收藏项目**，你将从 GitHub 上无延迟地接收所有发布通知～ ⭐️

<img width="100%" src="https://starify.komoridevs.icu/api/starify?owner=fllesser&repo=nonebot-plugin-parser" alt="starify" />

## 📖 介绍

| 平台    | 触发的消息形态                    | 视频 | 图集 | 音频 | 状态 |
| ------- | --------------------------------- | ---- | ---- | ---- | ---- |
| B 站    | av 号/BV 号/链接/短链/卡片/小程序 | ✅​  | ✅​  | ✅​  | ✅   |
| 抖音    | 链接(分享链接，兼容电脑端链接；直播间发封面卡片) | ✅​  | ✅​  | ❌️  | ✅   |
| 红果短剧| 链接(App分享短链/网页链接/纯文本分享) | ✅​  | ❌️  | ❌️  | 🧪   |
| 微博    | 链接(博文，视频，show, 文章)      | ✅​  | ✅​  | ❌️  | ✅   |
| 小红书  | 链接(含短链)/卡片                 | ✅​  | ✅​  | ❌️  | ✅   |
| 快手    | 链接(包含标准链接和短链)          | ✅​  | ✅​  | ❌️  | ✅   |
| acfun   | 链接                              | ✅​  | ❌️  | ❌️  | ✅   |
| youtube | 链接(含短链)                      | ✅​  | ❌️  | ✅​  | ✅   |
| tiktok  | 链接                              | ✅​  | ❌️  | ❌️  | ✅   |
| twitter | 链接                              | ✅​  | ✅​  | ❌️  | ✅   |
| Pixiv   | 链接(含 artworks)                 | ❌️  | ✅​  | ❌️  | ✅   |
| Telegram| 链接(t.me，需权限)               | ✅​  | ✅​  | ✅​  | ✅   |
| NGA     | 链接(帖子，主楼+前4楼回复)        | ❌️  | ✅​  | ❌️  | ✅   |
| 知乎    | 链接(专栏文章/回答/问题)          | ✅​  | ✅​  | ❌️  | ✅   |
| 网易云  | 链接(歌曲)                        | ❌️  | ❌️  | ✅​  | ✅   |
| QQ音乐  | 链接(歌曲)                        | ❌️  | ❌️  | ✅​  | ✅   |
| 酷狗    | 链接(歌曲分享)                    | ❌️  | ❌️  | ✅​  | ✅   |
| 汽水音乐| 链接(歌曲分享)                    | ❌️  | ❌️  | ✅​  | 🧪   |
| 虎扑    | 链接(BBS 帖子)                    | ❌️  | ✅​  | ❌️  | ✅   |
| 酷安    | 链接(动态)                        | ❌️  | ✅​  | ❌️  | ✅   |
| LOFTER  | 链接(图文/音乐帖，含短链)         | ❌️  | ✅​  | ❌️  | ✅   |
| 堆糖    | 链接(图集/blog)                   | ❌️  | ✅​  | ❌️  | ✅   |
| BUFF    | 链接(资讯/玩家秀)                 | ❌️  | ✅​  | ❌️  | ✅   |
| 小黑盒  | 链接(社区帖子)                    | ✅​  | ✅​  | ❌️  | 🧪   |
| ILLU    | 链接(文章/图集)                   | ❌️  | ✅​  | ❌️  | ✅   |
| 贴吧    | 链接(帖子主楼+回复)               | ✅​  | ✅​  | ❌️  | ✅   |

> [!Note]
> 状态列说明：✅ 表示已实测稳定；🧪 表示**实验性**，受上游接口/风控影响，可能不稳定：
> - **音乐类**：**网易云**已实测稳定，直连官方公开接口，**开箱即用无需配置**；**QQ 音乐**已基于 `qqmusic-api-python` 自建直连，免费歌曲**开箱即用**，VIP/付费歌曲用「parqq登录」扫码授权（凭证持久化）；**酷狗**直连官方接口（MD5 签名 + curl_cffi 绕过 SSA 反爬），**开箱即用无需配置**；**汽水**未实测成功；
> - **小黑盒**：签名算法已实现，但存在 **IP 级风控**（`show_captcha`），需配合代理或更换出口 IP。
> - **红果短剧**：App 分享短链 / 网页链接 / 纯文本分享均可解析；播放地址走番茄系 App 接口（首次解析自动注册设备并持久化，无需配置），CENC 加密流经 ffmpeg 解密（需安装 ffmpeg）。卡片标题标注集号（「第 N 集」取自接口的权威分集序 `vid_index`；接口不可用时降级为不标注）。

支持的链接，可参考 [测试链接](https://github.com/fllesser/nonebot-plugin-parser/blob/master/tests/others/test_urls.md)

## 🎨 效果图

插件默认启用 PIL 实现的通用媒体卡片渲染，效果图如下

<div align="center">

<img src="https://raw.githubusercontent.com/fllesser/nonebot-plugin-parser/refs/heads/resources/resources/renderdamine/video.png" width="160" />
<img src="https://raw.githubusercontent.com/fllesser/nonebot-plugin-parser/refs/heads/resources/resources/renderdamine/9_pic.png" width="160" />
<img src="https://raw.githubusercontent.com/fllesser/nonebot-plugin-parser/refs/heads/resources/resources/renderdamine/4_pic.png" width="160" />
<img src="https://raw.githubusercontent.com/fllesser/nonebot-plugin-parser/refs/heads/resources/resources/renderdamine/repost_video.png" width="160" />
<img src="https://raw.githubusercontent.com/fllesser/nonebot-plugin-parser/refs/heads/resources/resources/renderdamine/repost_2_pic.png" width="160" />

</div>

## 💿 安装

> [!Warning] 
> **如果你已经在使用 nonebot-plugin-resolver[2]，请在安装此插件前卸载**

<details>
<summary>使用 nb-cli 安装/更新</summary>
在 nonebot2 项目的根目录下打开命令行, 输入以下指令即可安装

    nb plugin install nonebot-plugin-parser --upgrade

使用 pypi 源更新

    nb plugin install nonebot-plugin-parser --upgrade -i https://pypi.org/simple

安装仓库 dev 分支

    uv pip install git+https://github.com/fllesser/nonebot-plugin-parser.git@dev

</details>

<details>
<summary>使用包管理器安装</summary>
在 nonebot2 项目的插件目录下, 打开命令行, 根据你使用的包管理器, 输入相应的安装命令
<details>
<summary>uv</summary>
使用 uv 安装

    uv add nonebot-plugin-parser

安装仓库 dev 分支

    uv add git+https://github.com/fllesser/nonebot-plugin-parser.git@master

</details>

<details>
<summary>pip</summary>

    pip install --upgrade nonebot-plugin-parser

</details>
<details>
<summary>pdm</summary>

    pdm add nonebot-plugin-parser

</details>
<details>
<summary>poetry</summary>

    poetry add nonebot-plugin-parser

</details>

打开 nonebot2 项目根目录下的 `pyproject.toml` 文件, 在 `[tool.nonebot]` 部分追加写入

    plugins = ["nonebot_plugin_parser"]

</details>

<details>
<summary>使用 nbr 安装(使用 uv 管理依赖可用)</summary>

[nbr](https://github.com/fllesser/nbr) 是一个基于 uv 的 nb-cli，可以方便地管理 nonebot2

    nbr plugin install nonebot-plugin-parser

使用 **pypi** 源安装

    nbr plugin install nonebot-plugin-parser -i "https://pypi.org/simple"

使用**清华源**安装

    nbr plugin install nonebot-plugin-parser -i "https://pypi.tuna.tsinghua.edu.cn/simple"

</details>

<details>
<summary>安装可选依赖</summary>

`ytdlp`, 用于解析 `youtube` 和 `tiktok` 视频

    uv add "nonebot-plugin-parser[ytdlp]"

[emosvg](https://github.com/fllesser/emosvg) 用于渲染 `emoji` 表情, 基于 `cairo` 和 `svg` 实现，`win/mac` 用户，请确保自己会配置 `cairo`, 插件默认使用的依赖于网络的 `apilmoji`，已缓存的 `emoji` 渲染速度略快于 `emosvg`

    uv add "nonebot-plugin-parser[emosvg]"

`htmlkit`, 无 js 渲染 `html`, 插件目前还没有供 `htmlkit` 使用的模版, 因此可忽略此依赖

    uv add "nonebot-plugin-parser[htmlkit]"

`htmlrender`, 使用 `playwright` 渲染 `html`, 插件自 `v2.5.0` 起已正式支持

    uv add "nonebot-plugin-parser[htmlrender]"

现版本推荐组合

    uv add "nonebot-plugin-parser[ytdlp,emosvg]"

`all` 顾名思义，安装所有可选依赖

    uv add "nonebot-plugin-parser[all]"

</details>

<details>
<summary>安装必要组件</summary>

部分解析依赖 `ffmpeg`

`ubuntu/debian`

    sudo apt-get install ffmpeg

其他 `Linux` 参考(原项目推荐): https://gitee.com/baihu433/ffmpeg

`Windows` 参考(原项目推荐): https://www.jianshu.com/p/5015a477de3c

`yt-dlp` 自 `2025.11.12` 起要求用户安装外部 `JavaScript Runtime`，参考 https://github.com/yt-dlp/yt-dlp/releases/tag/2025.11.12, 推荐安装 [Deno](https://deno.com)

`macOS / Linux`

    curl -fsSL https://deno.land/install.sh | sh

`windows`

    irm https://deno.land/install.ps1 | iex

</details>

<details>
<summary>Telegram 解析前置（可选）</summary>

Telegram 解析依赖 [tdl](https://github.com/iyear/tdl)（Telegram Downloader CLI）。
tdl 不在 PyPI，需手动安装二进制；登录后才能解析 t.me 链接。

`macOS / Linux`

    # 安装
    curl -fsSL https://docs.iyear.me/tdl/install.sh | bash

`windows` (PowerShell)

    # 安装
    irm https://docs.iyear.me/tdl/install.ps1 | iex

> 注意：tdl 不读取 `http_proxy`/`https_proxy` 环境变量，国内服务器请配置 `parser_tdl_proxy`。
> 登录会话默认存储于 `~/.tdl`，如需切换账号可用 `tdl login -n <namespace>` 并配置 `parser_tdl_ns`。

</details>

<details>
<summary>Telegram 登录方式（二选一）</summary>

tdl 的登录涉及二维码终端渲染和两步验证(2FA)密码交互，均依赖 TTY 终端环境。

**方式一：bot 全自动登录 `tg登录`（推荐）**

SUPERUSER 在 QQ 发送 `tg登录`，bot 会自动启动 tdl、把二维码渲染成 PNG 发回，
用户扫码后 bot 自动处理 2FA（账号开启两步验证时，再直接发送密码即可）。

> [!CAUTION]
> **平台限制**：`tg登录` 依赖 Unix 伪终端（pty），**仅支持 Linux / macOS / Docker / WSL**。
> Windows 原生环境不可用（`os.fork` / `pty` / `termios` 等 API 不存在）。
>
> Windows 用户请：
> - 在 **Docker 容器**内部署 bot 并登录（推荐），或
> - 在 **WSL** 内部署 bot 并登录，或
> - 改用下方「方式二」在终端手动登录后，把会话目录共享给 bot

**方式二：终端手动登录 `tdl login`**

在 tdl 安装好、且 bot 能访问到同一个 `~/.tdl` 会话目录的终端里执行：

    tdl login            # 扫码登录
    tdl login --type code  # 或手机验证码登录

登录成功后会话写入 `~/.tdl/data/<namespace>`，bot 即可解析 t.me 链接。
注意：bot 与登录终端必须共享同一用户主目录（`HOME`），否则 bot 读不到会话。

</details>

## ⚙️ 配置

<details>
<summary>配置项</summary>

```bash
# [可选] nonebot2 内置配置，若服务器上传带宽太低，建议调高，防止超时
API_TIMEOUT=30.0

# [可选] B 站 cookie, 必须含有 SESSDATA 项，可附加 B 站 AI 总结功能
# 如果需要长期使用此凭据则不应该在浏览器登录账户导致 cookie 被刷新，建议注册个小号获取
# 各项获取方式 https://nemo2011.github.io/bilibili-api/#/get-credential
# ac_time_value 相对特殊，仅用于刷新 Cookies
# B站网页打开开发者工具，进入控制台，输入 window.localStorage.ac_time_value 即可获取其值。
parser_bili_ck="SESSDATA=xxxxxxxxxx;ac_time_value=131231241231241"

# [可选] 允许的 B 站视频编码，越靠前的编码优先级越高
# 可选 "avc"(H.264，体积较大), "hev"(HEVC), "av01"(AV1)
# 后两项在不同设备可能有兼容性问题，如需完全避免，可只填一项，如 '["avc"]'
parser_bili_video_codes='["avc", "av01", "hev"]'

# [可选] B 站视频清晰度
# 360p(16), 480p(32), 720p(64), 1080p(80), 1080p+(112), 1080p_60(116), 4k(120)
parser_bili_video_quality=80

# [可选] 小红书 Cookie, 部分链接解析有水印，可填
parser_xhs_ck=""

# [可选] Youtube Cookie, Youtube 视频因人机检测下载失败，需填
parser_ytb_ck=""

# [可选] X(Twitter) Cookie(auth_token=xxx; ct0=xxx, 浏览器导出), 提升 X 直连接口限流额度
parser_x_ck=""

# [可选] PixivNow API 地址，支持自建或第三方 PixivNow 部署
# 参考 https://github.com/journey-ad/Pixiv-Illustration-Resolver
# 国内访问 Pixiv 需要代理，API 请求和图片下载均会使用 parser_proxy 配置的代理
parser_pixiv="https://pixivnow-lyart.vercel.app"

# [可选] 是否允许解析 R18 / R-18G 内容
# 默认为 false（不解析），设为 true 允许解析
parser_pixivR18=false

# [可选] 全局代理
# 所有媒体下载、curl_cffi 请求、yt-dlp 下载，以及 YouTube / TikTok / Pixiv / X 的接口请求默认走它；
# 国内平台（B站/抖音/微博等）的普通 httpx 请求默认直连，也不读环境变量里的 http_proxy / https_proxy
# 抖音 CDN 域名默认仍直连；部署机直连抖音 CDN 不通时，用 parser_douyin_cdn_via_proxy=true 让它们也走本代理
parser_proxy=None

# [可选] 是否校验 HTTPS 证书，默认 true
# 登录 Cookie 与全部媒体都经这条 TLS 链路；仅在部署环境证书链不完整（请求报证书错误）时才设为 false
parser_verify_ssl=true

# ── 抖音凭据（图文/实况照片解析受风控影响，普通视频帖无需配置）──

# [可选] 抖音登录态 ttwid Cookie（兜底凭据，推荐改用下方 parser_douyin_cookie）
# 从浏览器登录抖音后复制 ttwid Cookie；留空则纯图文仍可走分享页兜底解析
# 可用 SUPERUSER 指令 dyttwid <值> 热更新（持久化，优先级高于本项）
parser_douyin_ttwid=None

# [可选] 抖音完整登录态 Cookie（含 sessionid/sid_guard/odin_tt/ttwid 等，优先级高于 ttwid）
# 浏览器 F12 → Network → www.douyin.com → Request Headers → Cookie 整行复制
# 可用 SUPERUSER 指令 dycookie <整条 Cookie> 热更新（持久化，优先级最高）
parser_douyin_cookie=None

# [可选] 抖音访客 ID UIFID（secsdk 网页签名），进一步降低被风控返回空 body 的概率
# 完整 Cookie 内已含 UIFID 时可自动提取；SUPERUSER 指令 dyuifid <值> 优先级最高
parser_douyin_uifid=None

# [可选] 抖音 CDN 域名（douyinpic.com / snssdk.com 等）下载是否走 parser_proxy 代理
# 默认 False 直连；部署机直连抖音 CDN 不通（下载超时或 Connection reset）时设为 true
parser_douyin_cdn_via_proxy=false

# ── 抖音图文幻灯片 ──

# [可选] 抖音图文是否合成单条幻灯片视频发送（随 BGM 轮播），默认 true
# 关闭或 ffmpeg 不可用时回退逐张发图 + 逐条实况视频
# 群管理员可用 par抖音图文开启/关闭 指令按群切回「逐项发送」旧模式（持久化，优先于本项）
parser_douyin_note_slideshow=true

# [可选] 幻灯片每张图的目标展示时长（秒），图多时自动均摊，仅在 note_slideshow 开启时生效
parser_douyin_slideshow_per_image=5.0

# [可选] 幻灯片视频总时长上限（秒），超长 BGM 只取开头一段；<=0 视为不设上限
parser_douyin_slideshow_max_duration=60.0

# [可选] 幻灯片合成（ffmpeg）超时（秒），到时 kill 子进程并降级直发原始媒体
# <=0 回落 parser_video_send_timeout
parser_douyin_slideshow_timeout=90.0

# ── 抖音故事/App 端点（进阶，均留空不启用）──

# [可选] 抖音「故事」采集服务地址（MuMu 模拟器 + frida 常驻管线）
# 故事内容 web 端拿不到数据，配置后改调该服务采集；采集最长约 95 秒，
# 建议同时把 parser_parse_timeout 调到 110 以上
parser_douyin_story_service=None

# [可选] 故事采集服务鉴权 token（与服务端 DY_STORY_TOKEN 环境变量一致）
parser_douyin_story_token=None

# [可选] 抖音安卓 App 端点（aweme.snssdk.com）设备参数，JSON 对象或形似 JSON 的字符串
# open-api 形态被风控（空 body）时优先切换此形态；必填 iid/device_id/aid/version_code
# 不要把 Cookie/签名头填进本项（该链路本就免凭据）
parser_douyin_app_device_profile=None

# [可选] 音频解析，是否需要上传群文件
parser_need_upload=False

# [可选] 视频，图片，音频是否使用 base64 发送
# 注意：编解码和传输 base64 会占用更多的内存,性能和带宽, 甚至可能会使 websocket 连接崩溃
# 因此该配置项仅推荐 nonebot 和 协议端不在同一机器的用户配置
parser_use_base64=False

# [可选] 视频最大解析时长，单位：秒
parser_duration_maximum=480

# [可选] 音视频下载最大文件大小，单位 MB，超过该配置将阻断下载
parser_max_size=90

# [可选] 媒体后处理等待阈值（秒），只约束下载完成之后的阶段（GIF 转换、渲染卡片取材等），0 不限时
parser_video_send_timeout=30

# [可选] 解析顶层超时（秒），超时记录失败并打 warning，不再无限挂起；0 恢复不限时旧行为
parser_parse_timeout=90

# [可选] 解析失败即时重试次数（0 关闭），防平台偶发风控失败；超时与提示类异常不重试
parser_parse_retry_max=3

# [可选] 解析重试基础间隔（秒），按失败次数指数退避 1x → 2x → 4x；0 表示不等待
parser_parse_retry_delay=1.0

# [可选] 本地缓存目录容量上限，单位 MB，0 表示不限制
# 超过后每小时按最旧优先淘汰到上限的 90%（10 分钟内的新文件不动）；每天一次的全量清理不受影响
parser_cache_max_size_mb=0

# [可选] 全局禁止的解析
# 示例 parser_disabled_platforms=["bilibili", "douyin"] 表示禁止了哔哩哔哩和抖音
# 可选值: ["acfun", "bilibili", "buff", "coolapk", "douyin", "duitang", "heybox", "hongguo", "hupu", "illu", "kuaishou", "kugou", "lofter", "nga", "netease", "pixiv", "qsmusic", "qqmusic", "telegram", "tieba", "tiktok", "twitter", "weibo", "xiaohongshu", "youtube", "zhihu"]
parser_disabled_platforms='["twitter"]'

# [可选] 渲染器类型
# 可选 "default"(无图片渲染), "common"(PIL 通用图片渲染), "htmlrender"(htmlrender), "htmlkit"(htmlkit, 暂不可用)
parser_render_type="common"

# [可选] 是否在解析结果中附加原始URL
parser_append_url=False

# [可选] 解析状态表情回应（resolving/done/fail）开关，默认 true
# 纯装饰功能（解析时给消息加表情回应），不需要可设为 false 关闭
parser_reaction_enabled=true
# [可选] 表情回应图标（QQ/OneBot 路径），JSON：解析中/完成/失败三种状态的表情 id
# id 为 QQ 经典小表情编号或 unicode emoji 码点十进制（NapCat 支持，如 128064=👀、127881=🎉）
# 缺键/非数字值回落默认；其它适配器始终用 unicode 回退；管理页可可视化选择
parser_reaction_emojis='{"resolving": "424", "done": "144", "fail": "10060"}'

# [可选] Telegram 解析所用 tdl 二进制路径，默认走 PATH 查找
# 部署前需安装 tdl 并执行 `tdl login` 登录 Telegram 账号
parser_tdl_path="tdl"

# [可选] tdl session namespace，对应 `tdl login -n <ns>` 的命名空间
parser_tdl_ns="default"

# [可选] tdl 专用代理（tdl 不读取 http_proxy 环境变量，必须显式传入）
# 留空时沿用 parser_proxy
parser_tdl_proxy=None

# [可选] 强制解析前缀
# 仅在显式配置后生效；未配置时不会回退到机器人昵称
# 示例: parser_force_prefix="bot" 后，可使用 "bot+链接" 或 "bot 链接" 强制触发解析
parser_force_prefix=""

# [可选] 自定义渲染字体
# 配置字体文件名，并将字体文件放置于 localstore 生成的插件 config 目录下
# 例如: ./config/nonebot_plugin_parser/
parser_custom_font="LXGWZhenKaiGB-Regular.ttf"

# [可选] 是否需要转发媒体内容(超过 4 项时始终使用合并转发)
parser_need_forward_contents=True

# [可选] emoji 渲染 CDN
# 例如 ELK_SH_CDN = "https://emojicdn.elk.sh", MQRIO_DEV_CDN = "https://emoji-cdn.mqrio.dev"
parser_emoji_cdn="https://emojicdn.elk.sh"

# [可选] emoji 渲染样式 "apple", "google", "twitter", "facebook"(默认)
parser_emoji_style="facebook"

# [可选] 红果短剧 App 接口设备标识（一般无需配置）
# 首次解析红果时自动注册设备并持久化到插件数据目录；仅当自动注册被网络拦截时，
# 才需要从真机抓包同时填入以下两项
parser_hongguo_device_id=None
parser_hongguo_install_id=None

# [可选] 短链重定向到暂不支持解析的页面（如 B站会员购商城）时，是否启用浏览器截图兜底
# 需安装 [htmlrender] extras: uv add "nonebot-plugin-parser[htmlrender]" 并执行 playwright install chromium
parser_screenshot=True

# [可选] 截图是否整页（默认仅首屏）
parser_screenshot_full_page=False

# [可选] 异步解析 API（HTTP 提交链接返回任务 ID，轮询取结果；聊天解析也会入库供按链接查询）
# 端点契约见 src/nonebot_plugin_parser/api/routes.py。需安装 extras: uv add "nonebot-plugin-parser[api]"
# 四项齐备才注册路由（enabled + token + base_url + fastapi driver），缺任一仅 log 不报错
parser_api_enabled=false
# Bearer Token（建议 openssl rand -hex 32 生成），同时派生媒体 URL 签名密钥
# 轮换 token 会使已发出的媒体 URL 立即失效
parser_api_token=""
# 对外可达的基础地址（末尾 / 自动去除），必须是 QQ 协议端所在网络可达的地址；
# 媒体 URL 由它在响应时拼接（改配置不影响存量任务）
parser_api_base_url=""
# 同时解析的任务数上限
parser_api_max_concurrent=3
# 任务记录保留时长（秒）；queued/running 按创建时间、终态按结束时间过期，
# 过期任务连同媒体转存文件一并清理
parser_api_task_ttl=3600
# 媒体转存目录总配额（MB），预留-提交-回滚计数（按去重后的 inode 计费：
# 跨机缓存命中的硬链复用不重复计费），超限任务置失败并清理部分转存
parser_api_media_quota_mb=2048
# 媒体 URL 签名有效期（秒）；签名每次 GET 任务时现签，晚取晚发不过期
parser_api_media_sig_ttl=3600

# [可选] 解析失败链接本地记录 + 定时重试（记录到 data_dir/parse_failures.json；
# 重试无消息上下文，成功不回推）
parser_failure_retry_enabled=true
# 重试间隔（分钟）
parser_failure_retry_interval=10
# 单条失败链接最大重试次数，达到后停止重试（0 表示不重试）
parser_failure_retry_max=3

# [可选] 跨机解析结果缓存（相同链接复用上次完整解析结果，不重复解析/下载）
# 聊天链路与 API 自动共享：聊天命中直发渲染产物（跳过解析+渲染），解析成功也会种缓存；
# 前提：API 完整启用（清理 job 存在）且协议端能读到 api_media/ 目录（共享 data_dir 挂载）
# 详见 deploy/rcache-redis/。需安装 extras: uv add "nonebot-plugin-parser[rcache]"
# Redis 不可用时按未命中降级（熔断 30s），绝不影响解析主流程
parser_rcache_enabled=false
# Redis 连接串（插件专用 ACL 用户，部署见 deploy/rcache-redis/）
parser_rcache_redis_url=""
# 本机实例标识（跨机共享部署时每台必须唯一）
parser_rcache_instance_id=""
# 跨机共享密钥（各机一致，独立于 parser_api_token）；留空 = 仅本机条目生效
parser_rcache_shared_secret=""
# 对端实例映射（JSON：{"<instance_id>": "<对端 API base_url>"}），跨机拉取媒体用
parser_rcache_peer_map={}
# 缓存条目 TTL（秒），生效值不超过 parser_api_task_ttl - 600
parser_rcache_ttl=86400
# 不参与缓存的 handler keyword（精确匹配，默认直播类短时效内容；webcast.amemv 是抖音直播分享短链的落点）
parser_rcache_skip_keywords=["live.bili", "live.douyin", "webcast.amemv"]

# [可选] 同链接并发请求合并（默认开）：同一 (链接, 会话画像) 已有请求在解析时，
# 后到者等待其完成后按缓存命中处理，不再各自回源请求上游。置 false 恢复并行解析
parser_parse_coalesce=True

# [可选] Web 管理页（浏览器管理所有群的解析开关/运行时配置/黑名单，实时读取群列表）
# 访问 http://<host>:<port>/parser/admin；需安装 extras: uv add "nonebot-plugin-parser[api]"
# 三项齐备才注册路由（enabled + token + fastapi driver），缺任一仅 log 不报错
# 注意：全局平台开关持久化在 data_dir/disabled_platforms.json 的 "*" 键——若丢失管理页
# 访问能力且全局关停了解析，删除该文件的 "*" 键并重启即恢复全部群聊解析
parser_admin_page_enabled=false
# 管理页访问令牌（建议 openssl rand -hex 32 生成），独立于 parser_api_token：
# 管理页权限面远大于解析 API，不共享 token。请仅经内网/Tailscale 访问，勿暴露公网
# 部署约束：如经反向代理访问，代理必须覆写 X-Forwarded-For（否则鉴权失败限流可被
# 伪造 XFF 绕过/全部管理员共享一个限流桶）
parser_admin_page_token=""
```

</details>

<details>
<summary>内置默认字体</summary>

渲染默认使用 Adobe [Source Han Sans SC / 思源黑体](https://github.com/adobe-fonts/source-han-sans) 2.005 Regular 的子集，按 [SIL OFL 1.1](src/nonebot_plugin_parser/renders/resources/OFL.txt) 随插件分发。子集覆盖原内置字体（汉仪字体，无许可说明，已移除）的全部码位，外加 Latin、中文标点与常用符号，约 1.17 万码位 / 5.4MB。

按 OFL 对保留字体名称（RFN: `Source`）的要求，子集（修改版）的字体名改为 `Parsans SC`，原始出处记录在字体的 description / version 字段与 `OFL.txt` 中。可用 `parser_custom_font` 配置任意自定义字体覆盖默认值。

emoji 字形同样随插件分发：Google [Noto Color Emoji](https://github.com/googlefonts/noto-emoji) 的 COLRv1 矢量版（[SIL OFL 1.1](src/nonebot_plugin_parser/renders/resources/OFL-NotoColorEmoji.txt)，约 5.0MB），在模板字体链里排在文本字体之后。昵称、标题、正文里的 emoji 因此不再取决于部署环境的系统字体：容器里常见 emoji 被画成线框（带单色字形的字体排在彩色 emoji 字体之前）或方框（系统 emoji 字体版本旧，没有较新的 emoji）。`☀`、`♥` 这类文本 / emoji 两用码位，排在前面的文本字体有对应字形时按文本字形显示。

复现子集（`unicodes.txt` 为目标码位列表：原内置字体 cmap ∪ Latin ∪ 中文标点 ∪ 常用符号，与源字体 cmap 取交集）：

```bash
uvx --from fonttools pyftsubset SourceHanSansSC-Regular.otf \
  --unicodes-file=unicodes.txt \
  --output-file=SourceHanSansSC-Subset.otf \
  --layout-features='*' --name-IDs='*' --name-languages='*' --name-legacy \
  --notdef-outline --recalc-bounds --glyph-names
```

</details>

<details>
<summary>推荐的字体</summary>

- [LXGW ZhenKai / 霞鹜臻楷](https://github.com/lxgw/LxgwZhenKai) 效果图使用字体
- [LXGW Neo XiHei / 霞鹜新晰黑](https://github.com/lxgw/LxgwNeoXiHei)
- [LXGW Neo ZhiSong / 霞鹜新致宋 / 霞鶩新緻宋](https://github.com/lxgw/LxgwNeoZhiSong)
</details>

## 🎉 使用

|   指令   |         权限          | 需要@ | 范围 |       说明        |
| :------: | :-------------------: | :---: | :--: | :---------------: |
| 开启解析 | SUPERUSER/OWNER/ADMIN |  是   | 群聊 |     开启解析      |
| 关闭解析 | SUPERUSER/OWNER/ADMIN |  是   | 群聊 |     关闭解析      |
| 解析状态 | SUPERUSER/OWNER/ADMIN |  是   | 群聊 |  查看本群各平台解析开启状态  |
| par抖音图文开启 | SUPERUSER/OWNER/ADMIN |  是   | 群聊 | 抖音图文切回逐项发送(图片合并转发+BGM音频) |
| par抖音图文关闭 | SUPERUSER/OWNER/ADMIN |  是   | 群聊 | 恢复抖音图文合成视频模式(默认) |
|    bm    |           -           |  否   | 群聊 |   下载 B 站音频   |
|    ym    |           -           |  否   | 群聊 | 下载 youtube 音频 |
|  tg授权  |       SUPERUSER       |  否   | 任意 | 授权用户使用 TG 解析 |
| tg取消授权|      SUPERUSER       |  否   | 任意 | 取消 TG 解析授权  |
|  tg白名单|       SUPERUSER       |  否   | 任意 | 查看 TG 授权列表  |
|  tg登录  |       SUPERUSER       |  否   | 任意 | TG 扫码登录(生成二维码) |
|  blogin  |       SUPERUSER       |  否   | 私聊 | 扫码获取 B 站凭证 |
| parqq登录 |    SUPERUSER/授权用户   |  否   | 任意 | QQ 音乐扫码登录(获取 VIP 凭证) |
| parqq登出 |    SUPERUSER/授权用户   |  否   | 任意 | 清除 QQ 音乐登录态 |
| par网易云登录 <Cookie> | SUPERUSER/授权用户 |  否   | 任意 | 网易云手动导入 Cookie 登录(需含 MUSIC_U) |
| par网易云登出 |   SUPERUSER/授权用户   |  否   | 任意 | 清除网易云登录态 |

> `par抖音图文开启/关闭`、`parqq登录/登出`、`par网易云登录/登出` 等命令名跟随
> `parser_force_prefix`(未配置默认 `par`)。

### 👤 用户授权与黑名单

> [!Note]
> 细粒度授权:按「用户 + 受控项」授权,分**全局**(跨群生效)与**群组**(本群独立)两层,全局优先。
> 本节命令名跟随 `parser_force_prefix`(未配置默认 `par`),下文以 `par` 为例。
> 黑名单为**全局**封禁,命中后不解析、不响应功能指令(SUPERUSER 不可被拉黑,防锁死)。

| 命令 | 权限 | 范围 | 说明 |
| --- | --- | --- | --- |
| `par授权 @用户 [受控项...]` | SUPERUSER | 任意 | 本群授权(私聊触发=全局);不写受控项=授权全部 |
| `par全局授权 @用户 [受控项...]` | SUPERUSER | 任意 | 全局授权(跨群生效);不写受控项=授权全部 |
| `par取消授权 @用户 [受控项...]` | SUPERUSER | 任意 | 撤销授权(全局+本群);不写受控项=撤销全部 |
| `par授权查看` | SUPERUSER | 任意 | 查看全局 + 本群授权名单 |
| `par拉黑 @用户` | SUPERUSER | 任意 | 全局拉黑(不解析/不响应功能指令) |
| `par解除拉黑 @用户` | SUPERUSER | 任意 | 解除全局拉黑 |
| `par黑名单` | SUPERUSER | 任意 | 查看全局黑名单 |

**受控项(语义键,不含前缀):**

| 受控项 | 对应命令 | 说明 |
| --- | --- | --- |
| `强制解析` | 前缀强制解析(`par+链接`) | 平台被群管关闭后,授权用户可绕过 |
| `bilibili登录` | `blogin` | B 站扫码登录(仅私聊) |
| `网易云登录` | `par网易云登录`/`parwyy登录`/登出 | 网易云凭据管理 |
| `qq登录` | `parqq登录`/`parqq登出` | QQ 音乐凭据管理 |
| `抖音ttwid` | `dyttwid`/`dyttwid查看` | 抖音 ttwid 凭据 |
| `抖音cookie` | `dycookie`/`dycookie查看` | 抖音完整 Cookie 凭据 |
| `抖音uifid` | `dyuifid`/`dyuifid查看` | 抖音访客 ID(secsdk 网页签名) |

> 授权时输入受控项既可用语义键(如 `qq登录`),也可用带前缀的真实命令名(如 `parqq登录`),两者等价。不写受控项 = 授权全部。

### 🗃️ 结果缓存管理

> [!Note]
> 跨机结果缓存(Redis 共享)命中坏产物(如渲染缺陷修复上线前的旧缓存)时,可用以下命令清理,无需登机操作。
> 命令名跟随 `parser_force_prefix`(未配置默认 `par`),两台共享同一 Redis,任一台删除全局生效。

| 命令 | 权限 | 范围 | 说明 |
| --- | --- | --- | --- |
| `par查看缓存 [关键词]` | SUPERUSER | 任意 | 列出缓存条目(最近优先,最多 15 条);关键词按 url/标题/平台子串过滤 |
| `par删除缓存 <链接>` | SUPERUSER | 任意 | 按链接精确删除该条目(仅默认画像; 群开关/抖音图文模式等非默认画像条目用关键词或「全部」) |
| `par删除缓存 <序号>` | SUPERUSER | 任意 | 按「查看缓存」列表序号删除 |
| `par删除缓存 <关键词>` | SUPERUSER | 任意 | 按 url/标题/平台子串删除全部命中 |
| `par删除缓存 全部` | SUPERUSER | 任意 | 清空当前配置指纹下所有缓存条目 |
| `par缓存统计` | SUPERUSER | 任意 | 查看缓存运行状态(本机实例/对端/熔断/命中计数) |

**典型用法 1 ——「关闭解析 + 前缀强制解析授权」组合:**

群管 `@bot 关闭解析 抖音` 后,默认无人能解析抖音链接。此时 SUPERUSER 执行:

```
par授权 @张三 强制解析
```

张三便可在该群用 `par+抖音链接` 强制解析;其他未授权用户发抖音链接或前缀强制解析都被拦截。

**典型用法 2 —— 凭据命令下放:**

默认 `dycookie`/`parqq登录` 等凭据命令仅 SUPERUSER 可用。SUPERUSER 可授权指定用户代为维护凭据:

```
par全局授权 @运维 抖音cookie
```

运维即可在任何群/私聊执行 `dycookie <值>` / `dycookie查看`,无需 SUPERUSER 身份。

> 持久化数据存于 nonebot-plugin-localstore 数据目录:`user_grants.json` / `user_blacklist.json`。

### 🎵 点歌

> [!Note]
> 基于「网易云 / QQ 音乐 / 酷狗」三大服务点歌，前缀复用 `parser_force_prefix`（未配置默认 `par`）。

|         命令         | 权限 | 范围 |        说明        |
| -------------------- | --- | --- | ------------------ |
| `par点歌 <歌名>`     |  -  | 任意 | 三服务并发搜索，合并取前 10 首候选 |
| `par网易云 <歌名>` / `parwyy <歌名>` |  -  | 任意 | 仅网易云搜索 |
| `parqq <歌名>`       |  -  | 任意 | 仅 QQ 音乐搜索 |
| `par酷狗 <歌名>` / `parkg <歌名>` |  -  | 任意 | 仅酷狗搜索 |
| `par<序号>`（如 `par1`） |  -  | 任意 | 选择搜索结果中的第 N 首 |

- 三服务并发时，**单服务失败会被静默**，由其他服务补齐名额；**全部失败或指定服务失败**才会提示「搜索失败，请稍后重试」。
- 候选列表渲染为图片发送，按 `par<序号>` 选择；选定后复用对应平台的链接解析流程（音乐卡片 + 音频）。
- 选择窗口期为 **5 分钟**，且按用户 + 场景隔离（不同用户/群聊互不影响）。

> Telegram 解析需消耗本机 tdl 会话，仅 SUPERUSER 或被 SUPERUSER 授权（`tg授权 <@用户 或 数字用户ID>`；白名单按数字 ID 匹配，手打 `@用户名` 不生效）的用户可触发。
> 首次使用需登录：SUPERUSER 执行 `tg登录`，bot 会把二维码渲染成图片发回，用 Telegram App 扫码即可（会话写入 `~/.tdl`）。
> ⚠ `tg登录`（bot 全自动登录）仅支持 **Linux / macOS / Docker / WSL**，Windows 原生环境不可用。Windows 用户请使用容器/WSL 部署，或在终端执行 `tdl login` 手动登录（详见上方「Telegram 登录方式」）。

> QQ 音乐解析免费歌曲**开箱即用**；VIP/付费歌曲需 SUPERUSER 执行 `parqq登录`，bot 发回二维码后用手机 QQ 扫码授权，登录态会持久化保存（存于 nonebot-plugin-localstore 数据目录）。需重新登录时执行 `parqq登出` 后再次 `parqq登录`。

## 🧩 扩展

> [!IMPORTANT]
> 插件自 `v2.2.0` 版本开始支持自定义解析器，通过继承 `BaseParser` 类并实现 `platform`, `handle` 即可

<details>
<summary>完整示例</summary>

```python
from re import Match
from typing import ClassVar

from httpx import AsyncClient
from nonebot import require

require("nonebot_plugin_parser")
from nonebot_plugin_parser.parsers import BaseParser, Platform, handle


class ExampleParser(BaseParser):
    """示例视频网站解析器"""

    platform: ClassVar[Platform] = Platform(name="example", display_name="示例网站")

    @handle("ex.short", r"ex\.short/\w+)")
    async def _parse_short_link(self, searched: Match[str]):
        """解析短链"""
        url = f"https://{searched.group(0)}"
        # 重定向再解析，请确保重定向链接的 handle 存在
        # 比如 url 重定向到 example.com/... 就会调用 _parse 解析
        return await self.parse_with_redirect(url)

    @handle("example.com", r"example\.com/video/(?P<video_id>\w+)")
    @handle("exam.ple", r"exam\.ple/(?P<video_id>\w+)")
    async def _parse(self, searched: Match[str]):
        # 1. 提取视频 ID
        video_id = searched.group("video_id")

        # 2. 请求 API 获取视频信息
        async with AsyncClient(headers=self.headers, timeout=self.timeout) as client:
            resp = await client.get(f"https://api.example.com/video/{video_id}")
            resp.raise_for_status()
            data = resp.json()

        # 3. 提取数据
        title = data["title"]
        author_name = data["author"]["name"]
        avatar_url = data["author"]["avatar"]
        video_url = data["video_url"]
        cover_url = data["cover_url"]
        duration = data["duration"]
        timestamp = data["publish_time"]
        description = data.get("description", "")

        # 4. 视频内容
        author = self.create_author(author_name, avatar_url)
        video = self.create_video_content(video_url, cover_url, duration)

        # 5. 图集内容
        image_urls = data.get("images")
        images = self.create_image_contents(image_urls)

        # 6. 返回解析结果
        return self.result(
            title=title,
            text=description,
            author=author,
            contents=[video, *images],
            timestamp=timestamp,
            url=f"https://example.com/video/{video_id}",
        )
```

</details>
<details>
<summary>辅助函数</summary>

> 构建作者信息

```python
author = self.create_author(
    name="作者名",
    avatar_url="https://example.com/avatar.jpg",  # 可选，会自动下载
    description="个性签名",  # 可选
)
```

> 构建视频内容

```python
# 方式1：传入 URL，自动下载
video = self.create_video_content(
    url_or_task="https://example.com/video.mp4",
    cover_url="https://example.com/cover.jpg",  # 可选
    duration=120.5,  # 可选，单位：秒
)

# 方式2：传入已创建的下载任务
from nonebot_plugin_parser.download import DOWNLOADER

video_task = DOWNLOADER.download_video(url, ext_headers=self.headers)
video = self.create_video_content(url_or_task=video_task, cover_url=cover_url, duration=duration)
```

> 构建图集内容

```python
# 并发下载图集内容
images = self.create_image_contents(
    [
        "https://example.com/img1.jpg",
        "https://example.com/img2.jpg",
    ]
)
```

> 创建动图内容（GIF)，平台一般只提供视频（后续插件会做自动转为 gif 的处理)

```python
dynamics = self.create_dynamic_contents(
    [
        "https://example.com/dynamic1.mp4",
        "https://example.com/dynamic2.mp4",
    ]
)
```

> 重定向 url

```python
real_url = await self.get_redirect_url(
    url="https://short.url/abc",
    headers=self.headers,  # 可选
)
```

</details>

## 🌟 星星

[![Star History Chart](https://api.star-history.com/svg?repos=fllesser/nonebot-plugin-parser&type=date&legend=top-left)](https://www.star-history.com/#fllesser/nonebot-plugin-parser&type=date&legend=top-left)

## 🎉 致谢

[nonebot-plugin-resolver](https://github.com/zhiyu1998/nonebot-plugin-resolver)
[parse-video-py](https://github.com/wujunwei928/parse-video-py)
[nonebot-plugin-parser-lite](https://github.com/sokoko-org/nonebot-plugin-parser-lite) — 本项目的知乎、网易云、酷狗、酷我、汽水音乐、虎扑、酷安、LOFTER、堆糖、BUFF 平台解析器移植自此项目，特此致谢。

## 📄 许可与第三方声明

本项目按 [MIT](LICENSE) 许可发布。

`src/nonebot_plugin_parser/parsers/douyin/_abogus.py`（抖音 `a_bogus` 签名）为 GPL-3.0 来源代码（源自 [JoeanAmier/TikTokDownloader](https://github.com/JoeanAmier/TikTokDownloader)，经 [Evil0ctal/Douyin_TikTok_Download_API](https://github.com/Evil0ctal/Douyin_TikTok_Download_API) 转手），随本包分发：GPL-3.0 全文见 [`LICENSES/GPL-3.0.txt`](LICENSES/GPL-3.0.txt)。

仓库内其余第三方代码与资产的来源与署名详见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
