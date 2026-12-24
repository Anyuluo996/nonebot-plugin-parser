import re
import json
from random import choice

import msgspec
from msgspec import Struct, field
from msgspec.json import Decoder

# === 旧格式: 视频/实况照片 slides (aweme/v1/web/aweme/detail 返回 images[]) ===
# 兼容 slides 类型 (isPicture=false) 的旧 aweme_detail 结构


class AwemeStatus(Struct):
    """aweme_detail.status 状态标记 (仅声明删除判定所需字段)。

    已删作品的服务端行为有两种: aweme_detail 整个不下发 (filter/空), 或仍返回
    完整 detail 但 ``status.is_delete`` 置位。is_delete 服务端可能下发 bool 或
    int 两种形态, msgspec 严格模式两者均可解 (true→True, 1→1, 缺失→None)。
    """

    is_delete: bool | int | None = None

    @property
    def deleted(self) -> bool:
        return bool(self.is_delete)


class PlayAddr(Struct):
    url_list: list[str]


class Cover(Struct):
    url_list: list[str]


class Video(Struct):
    play_addr: PlayAddr
    cover: Cover | None = None
    duration: int = 0


class Image(Struct):
    url_list: list[str] = field(default_factory=list)
    video: Video | None = None


class Avatar(Struct):
    url_list: list[str]


class Author(Struct):
    nickname: str
    # avatar_larger: Avatar
    avatar_thumb: Avatar


class Music(Struct):
    """背景音乐 (BGM), 实况照片视频轨本身不含 BGM, 需单独提取后合并。

    与 Video.play_addr 同构的 url_list 在 music 下出现过两种字段名:
    - play_url: open-api 形态实测 (2026-09-27, slides/7689698548245879931,
      直链为 sf*-cdn-tos.douyinstatic.com 的 ies-music mp3);
    - play_addr: issue dump 的 picture 类型响应 (note/7450744229229235491)。
    msgspec 忽略未声明键, 只声明其一会静默丢掉另一形态的 BGM (幻灯片合成
    与实况 BGM 合并双双失效), 故两个字段名都声明, bgm_url 优先 play_url。
    """

    play_url: PlayAddr | None = None
    play_addr: PlayAddr | None = None

    @property
    def any_addr(self) -> PlayAddr | None:
        return self.play_url or self.play_addr


class SlidesData(Struct):
    """抖音图文/实况照片/普通视频单条数据 (旧 isPicture=false 格式)

    普通视频自抖音 2026-08 改版起改由 PC detail API 提供 (m/iesdouyin 分享页
    _ROUTER_DATA 不再含 videoInfoRes, 旧 parse_video 兜底已删除), 故 SlidesData 也
    承载普通视频: 此时 images 为空, 顶层 video 含 play_addr/cover/duration,
    由 parse_slides 统一输出。
    """

    author: Author
    desc: str
    create_time: int
    # 纯视频的 aweme_detail.images 为 null (实测 key 存在但值 None, 非缺失),
    # 故类型用 Optional 容忍 None; 图文/实况仍由 API 填充为 list,
    # 访问点统一 None-safe (见 image_urls / dynamic_urls / dynamic_cover_urls)。
    images: list[Image] | None = None
    video: Video | None = None
    music: Music | None = None
    """背景音乐; 实况照片视频轨本身静音, 需取 BGM 后用 ffmpeg 合并"""
    status: AwemeStatus | None = None
    """作品状态标记; 已删作品仍可能返回完整 detail 但 is_delete 置位"""

    @property
    def is_deleted(self) -> bool:
        """作品删除标记 (status.is_delete 置位)"""
        return bool(self.status and self.status.deleted)

    @property
    def name(self) -> str:
        return self.author.nickname

    @property
    def avatar_url(self) -> str:
        return choice(self.author.avatar_thumb.url_list)

    @property
    def bgm_url(self) -> str | None:
        """实况照片对应的 BGM URL, 无则 None"""
        if self.music and (addr := self.music.any_addr) and addr.url_list:
            return choice(addr.url_list)
        return None

    @property
    def image_urls(self) -> list[str]:
        # 跳过带 video 的图片(实况照片), 它们由 dynamic_urls 作为视频单独输出
        return [choice(img.url_list) for img in (self.images or []) if not img.video]

    @property
    def media_items(self) -> list[tuple[str, str]]:
        """按原帖顺序返回全部媒体项 ("image"|"video", 直链)。

        实况照片(images[].video 非空)计为 video 项, 静态图为 image 项;
        顺序与作者发布顺序一致, 供幻灯片合成按原序混排。
        """
        items: list[tuple[str, str]] = []
        for img in self.images or []:
            if img.video:
                items.append(("video", self._prefer_play_api(img.video.play_addr.url_list)))
            else:
                items.append(("image", choice(img.url_list)))
        return items

    @property
    def dynamic_urls(self) -> list[str]:
        """实况照片(live photo)对应的视频 URL

        使用 play_addr: 音频完整(含说话声)、无水印、无抖音片尾;
        download_addr 虽时长更长但会在结尾多拼一段抖音片尾, 且带水印。

        每个 url_list 里优先取官方 play API (/aweme/v1/play/) 形式,
        CDN 镜像 (douyinvod.com) 偶发 403/404, play API 更稳定。
        """
        urls = []
        for img in self.images or []:
            if not img.video:
                continue
            urls.append(self._prefer_play_api(img.video.play_addr.url_list))
        return urls

    @staticmethod
    def _prefer_play_api(url_list: list[str]) -> str:
        """优先返回官方 play API 形式的 URL, 其次随机选 CDN 镜像。"""
        for u in url_list:
            if "/aweme/v1/play" in u:
                return u
        return choice(url_list)

    @property
    def dynamic_cover_urls(self) -> list[str]:
        """实况照片视频对应的封面 URL"""
        covers = []
        for img in self.images or []:
            if not img.video:
                continue
            if img.video.cover:
                covers.append(choice(img.video.cover.url_list))
            else:
                covers.append(choice(img.url_list))
        return covers

    @property
    def create_time_seconds(self) -> int:
        """PC detail 接口旧格式 createTime 已是秒, 直接返回。"""
        return self.create_time

    # --- 普通视频相关 property (images 为空、video 存在时使用) ---
    # video.py 的 Video 结构 (play_addr/cover/duration) 与 detail API 的
    # aweme_detail.video 字段同名同构, 直接复用; 去水印逻辑 (playwm→play)
    @property
    def video_url(self) -> str | None:
        """普通 mp4 视频直链; 去水印 (playwm→play)。"""
        if not self.video:
            return None
        return choice(self.video.play_addr.url_list).replace("playwm", "play")

    @property
    def cover_url(self) -> str | None:
        """普通视频封面, 取自 video.cover (实况照片封面另见 dynamic_cover_urls)。"""
        if self.video and self.video.cover:
            return choice(self.video.cover.url_list)
        return None

    @property
    def duration_seconds(self) -> float:
        """视频时长 (秒); API 的 video.duration 是毫秒, 在此转秒。

        对齐 create_video_content / VideoContent.duration 的秒单位契约
        (曾误以毫秒直传, 渲染卡片时长放大 1000 倍)。
        """
        return self.video.duration / 1000 if self.video else 0.0


# === 新格式: isPicture=true 的 picture 类型图文 ===
# 字段是 pictureList[].url + pictureList[].videoBitRateList[].url
# 详见 issue DOuyin_Note_Slides_Decode_Failure 的真实响应 dump。
# 字段名映射用 field(name=...) 显式声明 camelCase JSON 字段。


class PictureVideoBitRate(Struct):
    """picture 类型单张图对应的实况视频码率列表项

    真实字段 (note/7450744229229235491 PC detail 响应):
        cover / url / width / height / bitRate / dataSize / format
        isH265 / fps / gearName / qualityType / backUrl
    """

    cover: str | None = None
    url: str = ""
    width: int = 0
    height: int = 0
    bit_rate: int = field(default=0, name="bitRate")
    data_size: int = field(default=0, name="dataSize")
    format: str = ""
    is_h265: int = field(default=0, name="isH265")
    fps: int = 0
    gear_name: str = field(default="", name="gearName")
    quality_type: int = field(default=0, name="qualityType")
    back_url: list = field(default_factory=list, name="backUrl")


class Picture(Struct):
    """picture 类型单张图

    静态图: 只有 url + width/height
    实况照片: url + videoBitRateList[0] (实况视频 mp4)
    """

    url: str
    width: int = 0
    height: int = 0
    video_bit_rate_list: list[PictureVideoBitRate] = field(default_factory=list, name="videoBitRateList")


class PictureSlidesData(Struct):
    """抖音 picture 类型图文 (isPicture=true, 返回 pictureList[])

    与 SlidesData 接口对齐: name / avatar_url / image_urls /
    dynamic_urls / dynamic_cover_urls / create_time_seconds,
    parse_slides 无需关心是哪种格式, 直接调同名 property 即可。

    createTime 来自 API 是**毫秒** (例如 1734761606000),
    通过 create_time_seconds 转换为秒, 对齐 result.timestamp 期望。
    """

    nickname: str
    desc: str
    create_time: int = field(name="createTime")  # 毫秒
    picture_list: list[Picture] = field(default_factory=list, name="pictureList")
    uid: str | int = ""
    aweme_id: str | int = field(default="", name="awemeId")
    is_picture: bool = field(default=True, name="isPicture")
    music: Music | None = None
    """背景音乐; 实况照片视频轨本身静音, 需取 BGM 后用 ffmpeg 合并"""
    status: AwemeStatus | None = None
    """作品状态标记; 已删作品仍可能返回完整 detail 但 is_delete 置位"""

    @property
    def is_deleted(self) -> bool:
        """作品删除标记 (status.is_delete 置位)"""
        return bool(self.status and self.status.deleted)

    @property
    def name(self) -> str:
        return self.nickname

    @property
    def avatar_url(self) -> str:
        # 新格式 aweme_detail 顶层不返回 author.avatar_thumb, 渲染层降级显示空头像
        return ""

    @property
    def bgm_url(self) -> str | None:
        """实况照片对应的 BGM URL, 无则 None"""
        if self.music and (addr := self.music.any_addr) and addr.url_list:
            return choice(addr.url_list)
        return None

    @property
    def create_time_seconds(self) -> int:
        """毫秒 -> 秒, 对齐 datetime.fromtimestamp 期望。"""
        return self.create_time // 1000

    @property
    def image_urls(self) -> list[str]:
        # 跳过带 video 的图片(实况照片), 它们由 dynamic_urls 作为视频单独输出
        return [p.url for p in self.picture_list if not p.video_bit_rate_list]

    @property
    def media_items(self) -> list[tuple[str, str]]:
        """按原帖顺序返回全部媒体项 ("image"|"video", 直链)。

        实况照片(videoBitRateList 非空)计为 video 项, 静态图为 image 项。
        """
        items: list[tuple[str, str]] = []
        for p in self.picture_list:
            if p.video_bit_rate_list:
                items.append(("video", p.video_bit_rate_list[0].url))
            else:
                items.append(("image", p.url))
        return items

    @property
    def dynamic_urls(self) -> list[str]:
        """实况照片(live photo)对应的视频 URL

        picture 类型 API 的 videoBitRateList[0].url **本身就是**官方
        /aweme/v1/play/ 形式 (如 sample 里的
        https://www.douyin.com/aweme/v1/play/?file_id=...&is_ssr=1
        &source=PackSourceEnum_AWEME_DETAIL), 无需像旧 SlidesData 那样
        在 url_list 里 _prefer_play_api 挑选。
        """
        urls = []
        for p in self.picture_list:
            if p.video_bit_rate_list:
                urls.append(p.video_bit_rate_list[0].url)
        return urls

    @property
    def dynamic_cover_urls(self) -> list[str]:
        """实况照片视频对应的封面 URL

        优先 videoBitRateList[0].cover (单独 live video 封面),
        没有则用 picture.url (静态图) 兜底。
        """
        covers = []
        for p in self.picture_list:
            if p.video_bit_rate_list:
                br = p.video_bit_rate_list[0]
                covers.append(br.cover or p.url)
        return covers

    # --- 普通视频相关 property: picture 类型不含普通 mp4, 对齐 SlidesData 接口 ---
    # decode_aweme_detail 返回 SlidesData | PictureSlidesData union, parse_slides
    # 统一调用 video_url 等需两端都定义, 否则 basedpyright 报 attribute 缺失。
    @property
    def video_url(self) -> str | None:
        return None

    @property
    def cover_url(self) -> str | None:
        return None

    @property
    def duration_seconds(self) -> float:
        return 0.0


# === 顶层响应结构 + 智能 dispatch ===
#
# msgspec 不支持未打 tag 的 Struct union, 用双 decoder + try/except 兜齐。
# - 旧 slides 格式必带 `author` + `images[]`
# - 新 picture 格式必带 `nickname` + `pictureList[]`
# 互斥无歧义, 旧格式失败自动试新格式。


class AwemeDetailRes(Struct):
    """PC web detail API 顶层 (旧 slides 格式)

    保留类名和 detail_decoder 是为了向后兼容老测试代码。
    """

    aweme_detail: SlidesData | None = None


# PC web detail API 解码器 (旧 slides 格式)
detail_decoder = Decoder(AwemeDetailRes)


class PictureDetailRes(Struct):
    """PC web detail API 顶层 (新 picture 格式)"""

    aweme_detail: PictureSlidesData | None = None


picture_detail_decoder = Decoder(PictureDetailRes)


# 智能 dispatch: 旧格式优先, 失败回退新格式
def decode_aweme_detail(
    raw: bytes,
) -> SlidesData | PictureSlidesData | None:
    """PC detail API 顶层响应解码, 自动选旧/新格式。

    Returns:
        解码后的 aweme_detail (SlidesData 或 PictureSlidesData) 或 None
    Raises:
        msgspec.ValidationError: 两种格式都不匹配时抛出原错误
    """
    try:
        aweme = detail_decoder.decode(raw).aweme_detail
        if aweme is not None:
            return aweme
    except msgspec.ValidationError:
        pass
    # 新格式
    return picture_detail_decoder.decode(raw).aweme_detail


# === 作品删除判定 ===
#
# aweme_detail 不存在时需区分「已删除」与「渠道过滤/风控」: 删除是确定性失败,
# 与 story_25_filter 同类, 应转 TipException 明确提示而非盲目重试。
# 判定规则对齐 Node 参照实现 jiexi 的错误分类 (2026-10-10):
# - filter_reason 形如 deleted / status_deleted / aweme_deleted ...;
# - status_msg / filter 提示语命中中英文「已删除」且不含「未删除」类否定。
_DELETED_REASON_RE = re.compile(r"^(?:(?:status|aweme|item|video)_)?deleted$", re.IGNORECASE)
_DELETED_HINT_RE = re.compile(
    r"(?:作品|视频|图文|内容)\s*(?:已(?:被)?删除|被删除)"
    # 带施动者的插入形态: "已被作者删除" (上限 {0,6} 防回溯)
    r"|(?:作品|视频|图文|内容)已被.{0,6}删除"
    r"|(?:this\s+)?(?:video|post|item|content)\s+(?:has\s+been|was|is)\s+deleted",
    re.IGNORECASE,
)
_NOT_DELETED_RE = re.compile(
    r"未(?:被)?删除|没有(?:被)?删除|并未(?:被)?删除"
    # 与施动者正向形态对应的否定: "未被作者删除"
    r"|未[^，。；]{0,6}删除|没有[^，。；]{0,6}删除"
    r"|not\s+(?:been\s+)?deleted",
    re.IGNORECASE,
)


def is_deleted_response(raw: bytes) -> bool:
    """判定 detail API 响应是否表明作品已删除。

    只有服务端的明确删除证据才判定删除; HTTP 错误、空响应、权限/版权过滤
    均不认定 (无法与「作品不可见」区分)。判定依据:

    - ``filter_detail.filter_reason`` 形如 ``deleted``/``status_deleted``;
    - ``status_msg`` / ``filter_detail.notice`` / ``filter_detail.detail_msg``
      命中中英文「已删除」提示, 且不含「未删除」类否定表述。
    """
    try:
        data = json.loads(raw)
    except Exception:
        return False
    if not isinstance(data, dict):
        return False
    filter_detail = data.get("filter_detail")
    filter_detail = filter_detail if isinstance(filter_detail, dict) else {}
    reason = filter_detail.get("filter_reason")
    if isinstance(reason, str) and _DELETED_REASON_RE.match(reason.strip()):
        return True
    hints = (data.get("status_msg"), filter_detail.get("notice"), filter_detail.get("detail_msg"))
    return any(
        isinstance(hint, str) and _DELETED_HINT_RE.search(hint) and not _NOT_DELETED_RE.search(hint) for hint in hints
    )


def extract_filter_reason(raw: bytes) -> str:
    """提取 detail API 响应的 ``filter_detail.filter_reason`` (无则空串)。

    内容被服务端过滤时 detail API 返回 ``aweme_detail: null`` + 非空
    ``filter_detail``。已知形态 ``story_25_filter`` (抖音「故事」, 2026-09-28
    实测 web 端全链路不下发数据: open-api/签名/Bytespider/登录 cookie/SSR
    分享页/真实浏览器渲染均拿不到), 属确定性失败, 与风控的偶发失败不同,
    调用方据此改抛 TipException 立即提示而非盲目重试。
    """
    try:
        data = json.loads(raw)
        detail = data.get("filter_detail")
        if isinstance(detail, dict):
            return str(detail.get("filter_reason") or "")
    except Exception:
        pass
    return ""


def extract_filter_detail_msg(raw: bytes) -> str:
    """提取 detail API 响应的服务端中文提示 ``filter_detail.detail_msg`` (无则空串)。

    服务端对过滤/受限作品自带的用户向文案 (如 status_friend_see 的
    「因作品权限设置，暂时无法查看，去看看其他作品吧」), 透传给用户比
    内部 reason 码更易懂; 未知 reason 兜底用。
    """
    try:
        data = json.loads(raw)
        detail = data.get("filter_detail")
        if isinstance(detail, dict):
            msg = detail.get("detail_msg")
            return msg if isinstance(msg, str) else ""
    except Exception:
        pass
    return ""


# 作品权限类过滤的固定文案: reason 码 → 用户提示。这类过滤 (好友可见/
# 私密作品) 是服务端权限判定, 游客态全渠道无解——2026-12-24 实测
# status_friend_see (7722467273815151720) open-api 与 App 端点同样
# aweme_detail: null, 与 story_25_filter 同类, 只能给准确提示。
PERMISSION_FILTER_TIPS = {
    "status_friend_see": "该作品设置了观看权限（仅好友可见），无法解析",
    "status_self_see": "该作品设置为仅自己可见，无法解析",
}


# 顶层结构(兼容旧的 slidesinfo v2 API): {"aweme_details": [...]}
class SlidesInfo(Struct):
    aweme_details: list[SlidesData] = field(default_factory=list)


# 旧 slidesinfo v2 API 解码器
decoder = Decoder(SlidesInfo)
