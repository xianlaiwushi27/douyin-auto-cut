"""
Step 3B（模块 3）：FFmpeg 剪辑拼接、轻度调色、BGM 自动闪避混音与 ASS 字幕烧录引擎。

工程防坑设计：
1. 将完整 filtergraph 落盘为 work/render/filter_complex.txt 方便排错，同时直接通过列表参数传给 FFmpeg，兼容 4.x~9.x 全版本；
2. 每个片段采用帧精确 -ss/-t 裁切并强制统一为 1080x1920 30fps，无缝硬切；
3. 主音轨与 BGM 采用 sidechaincompress 侧链闪避（人声出现自动压低 BGM）+ normalize=0 保持人声饱满 + loudnorm=-14 LUFS 抖音响度标准；
4. 自动处理 Windows 盘符冒号在 FFmpeg ass 滤镜中的转义。

用法：
    python -m src.step3_render_ffmpeg --timeline work/timeline.json --output output/final.mp4
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

from src.schema import Timeline
from src.step3_subtitle_ass import generate_ass_subtitles


def _escape_ffmpeg_filter_path(path: Path) -> str:
    """将路径转为 FFmpeg filter 参数安全格式（POSIX 斜杠 + 转义冒号与单引号）。"""
    try:
        rel = path.resolve().relative_to(Path.cwd().resolve())
        s = rel.as_posix()
    except ValueError:
        s = path.resolve().as_posix()
    return s.replace("\\", "/").replace(":", r"\:").replace("'", r"\'")


def run_step3(
    timeline_path: Path,
    output_mp4: Path,
    font_dir: Path = Path("assets/fonts"),
    work_dir: Path = Path("work/render"),
    color_enhance: bool = True,
) -> Path:
    """消费 timeline.json 并调用 FFmpeg 渲染导出最终抖音竖屏 MP4。"""
    tl = Timeline.model_validate(json.loads(timeline_path.read_text(encoding="utf-8-sig")))
    work_dir.mkdir(parents=True, exist_ok=True)
    output_mp4.parent.mkdir(parents=True, exist_ok=True)

    # 1. 生成 ASS 字幕文件
    ass_path = work_dir / "subtitles.ass"
    generate_ass_subtitles(tl, ass_path, font_dir=font_dir)

    # 2. 校验依赖的媒体文件存在
    voice_path = Path(tl.audio.voice_track)
    if not voice_path.exists():
        raise FileNotFoundError(f"主配音文件不存在: {voice_path}")

    bgm_path: Path | None = None
    if tl.audio.bgm_track:
        cand_bgm = Path(tl.audio.bgm_track)
        if cand_bgm.exists():
            bgm_path = cand_bgm
        else:
            print(f"[Step 3 WARN] 配置的 BGM 不存在 ({cand_bgm})，本次将仅输出主配音轨")

    # 3. 构造 FFmpeg 输入参数与 filter_complex 脚本
    cmd: list[str] = ["ffmpeg", "-y"]
    filter_lines: list[str] = []

    w, h, fps = tl.meta.width, tl.meta.height, tl.meta.fps
    n_segs = len(tl.video_segments)

    for idx, seg in enumerate(tl.video_segments):
        clip_file = Path(seg.clip_path)
        if not clip_file.exists():
            raise FileNotFoundError(f"画面切片 seg_id={seg.seg_id} 引用的素材不存在: {clip_file}")

        seg_dur = round(seg.src_end - seg.src_start, 3)
        cmd.extend(["-ss", f"{seg.src_start:.3f}", "-t", f"{seg_dur:.3f}", "-i", str(clip_file)])
        filter_lines.append(
            f"[{idx}:v]setpts=PTS-STARTPTS,fps={fps},"
            f"scale={w}:{h}:force_original_aspect_ratio=increase,"
            f"crop={w}:{h},setsar=1[v{idx}]"
        )

    # 拼接全部视频段
    concat_inputs = "".join(f"[v{i}]" for i in range(n_segs))
    filter_lines.append(f"{concat_inputs}concat=n={n_segs}:v=1:a=0[v_cat]")

    # 轻度暖色调色增强（让手机实拍画面更通透）
    v_label = "v_cat"
    if color_enhance:
        filter_lines.append(f"[{v_label}]eq=contrast=1.04:saturation=1.08:brightness=0.015[v_eq]")
        v_label = "v_eq"

    # 烧录 ASS 字幕
    ass_escaped = _escape_ffmpeg_filter_path(ass_path)
    if font_dir.exists():
        fontsdir_escaped = _escape_ffmpeg_filter_path(font_dir)
        filter_lines.append(f"[{v_label}]ass='{ass_escaped}':fontsdir='{fontsdir_escaped}'[v_out]")
    else:
        filter_lines.append(f"[{v_label}]ass='{ass_escaped}'[v_out]")

    # 音频输入与混音（主配音 + 可选 BGM 闪避 + 抖音响度统一）
    voice_idx = n_segs
    cmd.extend(["-i", str(voice_path)])
    total_dur = tl.meta.total_duration
    target_lufs = tl.audio.target_lufs

    if bgm_path is not None:
        bgm_idx = n_segs + 1
        cmd.extend(["-stream_loop", "-1", "-i", str(bgm_path)])
        bgm_vol_db = tl.audio.bgm_volume_db
        fade_out_start = max(0.0, total_dur - 1.0)

        if tl.audio.ducking:
            filter_lines.append(
                f"[{voice_idx}:a]aformat=sample_rates=48000:channel_layouts=stereo,asplit=2[v_sc][v_mix]"
            )
            filter_lines.append(
                f"[{bgm_idx}:a]aformat=sample_rates=48000:channel_layouts=stereo,"
                f"atrim=0:{total_dur:.3f},asetpts=PTS-STARTPTS,"
                f"volume={bgm_vol_db:.1f}dB,afade=t=out:st={fade_out_start:.3f}:d=1.0[bgm_lvl]"
            )
            filter_lines.append(
                "[bgm_lvl][v_sc]sidechaincompress=threshold=0.02:ratio=6:attack=40:release=350[bgm_duck]"
            )
            filter_lines.append(
                f"[v_mix][bgm_duck]amix=inputs=2:duration=first:dropout_transition=0:normalize=0,"
                f"loudnorm=I={target_lufs:.1f}:TP=-1.5:LRA=11[a_out]"
            )
        else:
            filter_lines.append(
                f"[{voice_idx}:a]aformat=sample_rates=48000:channel_layouts=stereo[v_mix]"
            )
            filter_lines.append(
                f"[{bgm_idx}:a]aformat=sample_rates=48000:channel_layouts=stereo,"
                f"atrim=0:{total_dur:.3f},asetpts=PTS-STARTPTS,"
                f"volume={bgm_vol_db:.1f}dB,afade=t=out:st={fade_out_start:.3f}:d=1.0[bgm_lvl]"
            )
            filter_lines.append(
                f"[v_mix][bgm_lvl]amix=inputs=2:duration=first:dropout_transition=0:normalize=0,"
                f"loudnorm=I={target_lufs:.1f}:TP=-1.5:LRA=11[a_out]"
            )
    else:
        filter_lines.append(
            f"[{voice_idx}:a]aformat=sample_rates=48000:channel_layouts=stereo,"
            f"loudnorm=I={target_lufs:.1f}:TP=-1.5:LRA=11[a_out]"
        )

    filter_graph = ";\n".join(filter_lines)
    filter_script_path = work_dir / "filter_complex.txt"
    filter_script_path.write_text(filter_graph + "\n", encoding="utf-8")

    cmd.extend(
        [
            "-filter_complex",
            ";".join(filter_lines),
            "-map",
            "[v_out]",
            "-map",
            "[a_out]",
            "-c:v",
            "libx264",
            "-preset",
            "medium",
            "-crf",
            "20",
            "-pix_fmt",
            "yuv420p",
            "-r",
            str(fps),
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-ar",
            "48000",
            "-shortest",
            "-movflags",
            "+faststart",
            str(output_mp4),
        ]
    )

    print(f"[Step 3] 正在渲染最终成片 ({n_segs} 段画面 | {len(tl.subtitles)} 条字幕 | 总长 {total_dur:.2f}s) ...")
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"FFmpeg 渲染失败:\n{proc.stderr[-1200:]}")

    print(f"[Step 3] 渲染成功！成片已输出至: {output_mp4}")
    return output_mp4


def main() -> int:
    parser = argparse.ArgumentParser(description="Step 3: FFmpeg 视频渲染与字幕烧录")
    parser.add_argument("--timeline", type=Path, default=Path("work/timeline.json"), help="timeline.json 路径")
    parser.add_argument("--output", type=Path, default=Path("output/final.mp4"), help="输出成片 MP4 路径")
    parser.add_argument("--font-dir", type=Path, default=Path("assets/fonts"), help="免费商用字体目录")
    parser.add_argument("--no-color", action="store_true", help="关闭默认轻度增艳调色")
    args = parser.parse_args()

    try:
        run_step3(
            args.timeline,
            args.output,
            font_dir=args.font_dir,
            color_enhance=not args.no_color,
        )
        return 0
    except Exception as exc:
        print(f"[Step 3 ERROR] {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
