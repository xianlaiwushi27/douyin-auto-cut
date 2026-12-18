"""
标准数据契约定义（严禁同学私自修改字段名与类型）。

包含三份结构化 JSON Schema：
1. BriefConfig      -> brief.json（输入卖点与视频需求）
2. ClipsIndex       -> clips_index.json（模块 1 输出 -> 模块 2 输入）
3. Timeline         -> timeline.json（模块 2 输出 -> 模块 3 渲染输入）
"""

from __future__ import annotations

from typing import Literal
from pydantic import BaseModel, Field, model_validator


# ============================================================
# 0. 输入卖点配置 (brief.json)
# ============================================================


class BriefConfig(BaseModel):
    """输入业务卖点与生成偏好配置。"""

    topic: str = Field(..., min_length=1, description="视频主题/产品或场景名称")
    selling_points: list[str] = Field(
        ..., min_length=1, description="希望在口播中突出的核心卖点列表"
    )
    target_duration_sec: float = Field(
        default=30.0, ge=10.0, le=90.0, description="目标成片时长（秒），建议 25~45s"
    )
    tone: str = Field(
        default="口语化、自然真实、节奏明快",
        description="口播语气风格描述",
    )
    subtitle_style: Literal["bottom_clean", "lower_center_highlight"] = Field(
        default="lower_center_highlight",
        description="字幕风格：bottom_clean（底部简洁）或 lower_center_highlight（中偏下关键词标黄放大）",
    )
    call_to_action: str = Field(
        default="",
        description="结尾引导语方向（可留空，由编剧自动生成）",
    )


# ============================================================
# 1. 素材建档索引 (clips_index.json)
# ============================================================


class HighlightSegment(BaseModel):
    """单段素材内推荐截取的高光切片。"""

    start: float = Field(..., ge=0.0, description="高光片段起始时间（秒）")
    end: float = Field(..., gt=0.0, description="高光片段结束时间（秒）")
    desc: str = Field(..., min_length=1, description="该高光片段的画面描述")
    score: float = Field(..., ge=0.0, le=10.0, description="视觉吸引力评分（0~10）")

    @model_validator(mode="after")
    def validate_bounds(self) -> "HighlightSegment":
        if self.end <= self.start:
            raise ValueError(f"高光片段 end ({self.end}) 必须大于 start ({self.start})")
        if (self.end - self.start) < 1.0:
            raise ValueError(
                f"高光片段时长过短 ({self.end - self.start:.2f}s)，至少需要 1.0s"
            )
        return self


class ClipRecord(BaseModel):
    """单段标准化视频素材的元信息与多模态建档记录。"""

    clip_id: str = Field(..., pattern=r"^[a-zA-Z0-9_-]+$", description="素材唯一编号，如 clip_001")
    path: str = Field(..., min_length=1, description="相对于项目根目录的标准化视频路径")
    duration: float = Field(..., gt=0.0, description="素材总时长（秒）")
    width: int = Field(default=1080, gt=0)
    height: int = Field(default=1920, gt=0)
    fps: float = Field(default=30.0, gt=0.0)
    shot_type: Literal["wide", "medium", "closeup", "action"] = Field(
        ..., description="镜头景别：wide(全景)/medium(中景)/closeup(特写)/action(动态过程)"
    )
    summary: str = Field(..., min_length=1, description="画面内容的客观描述")
    tags: list[str] = Field(default_factory=list, description="关键词标签列表")
    quality_score: float = Field(..., ge=0.0, le=10.0, description="画面清晰度与稳定性评分（0~10）")
    highlights: list[HighlightSegment] = Field(
        default_factory=list, description="推荐高光片段列表（避开首尾抖动帧）"
    )

    @model_validator(mode="after")
    def validate_highlights_within_duration(self) -> "ClipRecord":
        for idx, hl in enumerate(self.highlights):
            if hl.end > self.duration + 0.05:
                raise ValueError(
                    f"素材 {self.clip_id} 的 highlights[{idx}].end ({hl.end}) "
                    f"超出素材总时长 ({self.duration})"
                )
        return self


class ClipsIndex(BaseModel):
    """规范 1：模块 1 输出的素材总索引。"""

    version: Literal["1.0"] = "1.0"
    normalized_dir: str = Field(..., min_length=1, description="标准化素材所在目录（相对路径）")
    clips: list[ClipRecord] = Field(..., min_length=1, description="素材记录列表")

    @model_validator(mode="after")
    def validate_unique_clip_ids(self) -> "ClipsIndex":
        ids = [c.clip_id for c in self.clips]
        if len(ids) != len(set(ids)):
            raise ValueError("clips 中存在重复的 clip_id")
        return self


# ============================================================
# 2. 剪辑时间轴 (timeline.json)
# ============================================================


class TimelineMeta(BaseModel):
    """成片输出规格。"""

    width: int = Field(default=1080, gt=0)
    height: int = Field(default=1920, gt=0)
    fps: int = Field(default=30, gt=0)
    total_duration: float = Field(..., gt=0.0, description="成片总时长（秒）")


class AudioConfig(BaseModel):
    """主音轨与背景音乐配置。"""

    voice_track: str = Field(..., min_length=1, description="主配音音频文件路径（相对路径）")
    bgm_track: str | None = Field(default=None, description="背景音乐文件路径（可为空）")
    bgm_volume_db: float = Field(
        default=-22.0, ge=-40.0, le=0.0, description="BGM 基础音量（dB），建议 -24 ~ -20"
    )
    ducking: bool = Field(default=True, description="人声出现时是否自动压低 BGM")
    target_lufs: float = Field(
        default=-14.0, ge=-24.0, le=-8.0, description="抖音响度标准，建议 -14.0 LUFS"
    )


class VideoSegment(BaseModel):
    """时间轴上的单个画面切片（渲染时统一静音）。"""

    seg_id: int = Field(..., ge=1, description="片段顺序编号，从 1 开始递增")
    clip_id: str = Field(..., min_length=1, description="引用的素材编号")
    clip_path: str = Field(..., min_length=1, description="标准化素材路径（相对路径）")
    src_start: float = Field(..., ge=0.0, description="原素材截取起点（秒）")
    src_end: float = Field(..., gt=0.0, description="原素材截取终点（秒）")
    dst_start: float = Field(..., ge=0.0, description="在成片时间轴上的起点（秒）")
    dst_end: float = Field(..., gt=0.0, description="在成片时间轴上的终点（秒）")

    @model_validator(mode="after")
    def validate_segment_timing(self) -> "VideoSegment":
        if self.src_end <= self.src_start:
            raise ValueError(f"seg_id={self.seg_id}: src_end 必须大于 src_start")
        if self.dst_end <= self.dst_start:
            raise ValueError(f"seg_id={self.seg_id}: dst_end 必须大于 dst_start")
        src_len = self.src_end - self.src_start
        dst_len = self.dst_end - self.dst_start
        if abs(src_len - dst_len) > 0.05:
            raise ValueError(
                f"seg_id={self.seg_id}: 原素材截取时长 ({src_len:.3f}s) 与成片占位时长 "
                f"({dst_len:.3f}s) 误差超过 0.05s"
            )
        return self


class SubtitleItem(BaseModel):
    """单条字幕及其高亮关键词配置。"""

    start: float = Field(..., ge=0.0, description="字幕出现时间（秒）")
    end: float = Field(..., gt=0.0, description="字幕消失时间（秒）")
    text: str = Field(..., min_length=1, description="单屏字幕文本（建议 6~16 字）")
    highlights: list[str] = Field(
        default_factory=list, description="本句中需要放大标黄的关键词（建议 0~2 个）"
    )
    style: Literal["bottom_clean", "lower_center_highlight"] = Field(
        default="lower_center_highlight",
        description="字幕排版风格",
    )

    @model_validator(mode="after")
    def validate_subtitle_timing(self) -> "SubtitleItem":
        if self.end <= self.start:
            raise ValueError(f"字幕 '{self.text}' 的 end ({self.end}) 必须大于 start ({self.start})")
        return self


class Timeline(BaseModel):
    """规范 2：模块 2 输出、模块 3 消费的剪辑总时间轴。"""

    version: Literal["1.0"] = "1.0"
    meta: TimelineMeta
    audio: AudioConfig
    video_segments: list[VideoSegment] = Field(..., min_length=1)
    subtitles: list[SubtitleItem] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_timeline_integrity(self) -> "Timeline":
        # 1. 校验画面段首尾无缝衔接
        segs = self.video_segments
        if segs[0].dst_start > 0.05:
            raise ValueError(f"首个画面片段 dst_start ({segs[0].dst_start}s) 必须从 0.0 开始")
        for i in range(1, len(segs)):
            gap = abs(segs[i].dst_start - segs[i - 1].dst_end)
            if gap > 0.05:
                raise ValueError(
                    f"画面片段 seg_id={segs[i - 1].seg_id} (dst_end={segs[i - 1].dst_end}s) "
                    f"与 seg_id={segs[i].seg_id} (dst_start={segs[i].dst_start}s) 之间存在缝隙或重叠 ({gap:.3f}s)"
                )

        # 2. 校验画面总时长与 meta.total_duration 一致
        last_end = segs[-1].dst_end
        if abs(last_end - self.meta.total_duration) > 0.2:
            raise ValueError(
                f"画面总时长 ({last_end:.3f}s) 与 meta.total_duration "
                f"({self.meta.total_duration:.3f}s) 误差超过 0.2s"
            )

        # 3. 校验字幕严格有序且不重叠、不越界
        for i, sub in enumerate(self.subtitles):
            if sub.end > self.meta.total_duration + 0.2:
                raise ValueError(
                    f"字幕[{i}] '{sub.text}' 的 end ({sub.end}s) 超出总时长 ({self.meta.total_duration}s)"
                )
            if i > 0 and sub.start < self.subtitles[i - 1].end - 0.02:
                raise ValueError(
                    f"字幕[{i - 1}] (end={self.subtitles[i - 1].end}s) 与字幕[{i}] "
                    f"(start={sub.start}s) 存在时间重叠"
                )
        return self
