"""
Step 0（组长提供）：手机原始素材强制标准化预处理。

解决手机实拍素材的四大常见工程雷区：
1. 可变帧率 (VFR) 导致的拼接花屏与音画漂移 -> 统一转为恒定 30fps (CFR)
2. 手机旋转元数据 (Rotation Metadata) 导致的倒立/侧翻 -> 解码自动旋正，输出纯净像素
3. 混入横屏 (16:9) 素材导致直接裁切切坏主体 -> 横屏自动使用“上下高斯模糊背景铺底”转为 1080x1920
4. 中文/空格/特殊字符文件名导致 FFmpeg 命令行报错 -> 统一重命名为 clip_001.mp4 并记录 manifest.json

用法：
    python -m src.step0_normalize --input input --output work/normalized
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

VIDEO_EXTENSIONS = {".mp4", ".mov", ".m4v", ".mkv", ".avi", ".webm"}
TARGET_W = 1080
TARGET_H = 1920
TARGET_FPS = 30


def probe_video(video_path: Path) -> dict:
    """使用 ffprobe 获取视频的真实显示尺寸（含旋转校正）与时长。"""
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-select_streams",
        "v:0",
        "-show_entries",
        "stream=width,height,duration:stream_tags=rotate:stream_side_data=rotation:format=duration",
        "-of",
        "json",
        str(video_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=True)
    data = json.loads(res.stdout)

    streams = data.get("streams", [])
    if not streams:
        raise ValueError(f"未检测到视频流: {video_path}")
    stream = streams[0]

    width = int(stream["width"])
    height = int(stream["height"])

    # 检测旋转角度（兼容旧版 tags.rotate 与新版 side_data_list.rotation）
    rotation = 0
    tags = stream.get("tags") or {}
    if "rotate" in tags:
        try:
            rotation = int(float(tags["rotate"]))
        except ValueError:
            rotation = 0
    for sd in stream.get("side_data_list") or []:
        if "rotation" in sd:
            try:
                rotation = int(float(sd["rotation"]))
            except ValueError:
                pass

    if abs(rotation) % 180 == 90:
        display_w, display_h = height, width
    else:
        display_w, display_h = width, height

    dur_raw = stream.get("duration") or (data.get("format") or {}).get("duration")
    if dur_raw is None:
        raise ValueError(f"无法读取视频时长: {video_path}")
    duration = float(dur_raw)

    return {
        "display_width": display_w,
        "display_height": display_h,
        "rotation": rotation,
        "duration": round(duration, 3),
    }


def build_normalize_filter(display_w: int, display_h: int) -> str:
    """
    根据素材真实宽高比生成滤镜链：
    - 竖屏或方形 (display_h >= display_w): 等比缩放并居中裁切填满 1080x1920（不拉伸）
    - 横屏 (display_w > display_h): 生成高斯模糊竖屏背景 + 横屏主体等比居中叠加（不裁坏主体）
    """
    if display_h >= display_w:
        return (
            f"scale={TARGET_W}:{TARGET_H}:force_original_aspect_ratio=increase,"
            f"crop={TARGET_W}:{TARGET_H},"
            f"setsar=1"
        )
    return (
        f"split=2[bg][fg];"
        f"[bg]scale={TARGET_W}:{TARGET_H}:force_original_aspect_ratio=increase,"
        f"crop={TARGET_W}:{TARGET_H},boxblur=25:5[bg_blur];"
        f"[fg]scale={TARGET_W}:-2:force_original_aspect_ratio=decrease[fg_scaled];"
        f"[bg_blur][fg_scaled]overlay=(W-w)/2:(H-h)/2,setsar=1"
    )


def normalize_single_video(src: Path, dst: Path, keep_audio: bool = False) -> dict:
    """将单段原始手机视频标准化转码为 1080x1920 30fps CFR H.264 MP4。"""
    meta = probe_video(src)
    vf = build_normalize_filter(meta["display_width"], meta["display_height"])

    cmd = [
        "ffmpeg",
        "-y",
        "-i",
        str(src),
        "-vf",
        vf,
        "-r",
        str(TARGET_FPS),
        "-fps_mode",
        "cfr",
        "-c:v",
        "libx264",
        "-preset",
        "medium",
        "-crf",
        "20",
        "-pix_fmt",
        "yuv420p",
        "-movflags",
        "+faststart",
    ]
    if keep_audio:
        cmd.extend(["-c:a", "aac", "-ar", "48000", "-ac", "2", "-b:a", "128k"])
    else:
        cmd.append("-an")

    cmd.append(str(dst))

    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"FFmpeg 转码失败 ({src.name}):\n{proc.stderr[-800:]}")

    out_meta = probe_video(dst)
    return {
        "original_name": src.name,
        "orientation": "vertical" if meta["display_height"] >= meta["display_width"] else "horizontal_blurred_pad",
        "duration": out_meta["duration"],
        "width": TARGET_W,
        "height": TARGET_H,
        "fps": float(TARGET_FPS),
    }


def run_step0(input_dir: Path, output_dir: Path, keep_audio: bool = False) -> Path:
    """批量标准化 input_dir 下的所有视频素材，并输出 manifest.json。"""
    if not input_dir.exists():
        raise FileNotFoundError(f"输入素材目录不存在: {input_dir}")

    video_files = sorted(
        p for p in input_dir.iterdir()
        if p.is_file() and p.suffix.lower() in VIDEO_EXTENSIONS
    )
    if not video_files:
        raise RuntimeError(
            f"在 {input_dir} 下未找到任何视频文件（支持扩展名: {', '.join(sorted(VIDEO_EXTENSIONS))}）"
        )

    output_dir.mkdir(parents=True, exist_ok=True)
    manifest_items = []

    print(f"[Step 0] 发现 {len(video_files)} 段原始视频，开始标准化转码 -> {output_dir}")
    for idx, src in enumerate(video_files, start=1):
        clip_id = f"clip_{idx:03d}"
        dst = output_dir / f"{clip_id}.mp4"
        print(f"  ({idx}/{len(video_files)}) {src.name} -> {dst.name} ...")
        info = normalize_single_video(src, dst, keep_audio=keep_audio)
        # 统一使用 POSIX 风格相对路径，避免 Windows 反斜杠在跨平台/FFmpeg 滤镜中引发转义问题
        rel_path = dst.as_posix()
        manifest_items.append({"clip_id": clip_id, "path": rel_path, **info})

    manifest_path = output_dir / "manifest.json"
    manifest_path.write_text(
        json.dumps({"normalized_dir": output_dir.as_posix(), "clips": manifest_items}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"[Step 0] 完成！共标准化 {len(manifest_items)} 段素材，清单已写入: {manifest_path}")
    return manifest_path


def main() -> int:
    parser = argparse.ArgumentParser(description="Step 0: 手机实拍素材标准化转码")
    parser.add_argument("--input", type=Path, default=Path("input"), help="原始视频目录（默认 input/）")
    parser.add_argument("--output", type=Path, default=Path("work/normalized"), help="标准化输出目录")
    parser.add_argument("--keep-audio", action="store_true", help="保留原始音轨（v0.1 默认静音去杂音）")
    args = parser.parse_args()

    try:
        run_step0(args.input, args.output, keep_audio=args.keep_audio)
        return 0
    except Exception as exc:
        print(f"[Step 0 ERROR] {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
