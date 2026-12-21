"""
统一 JSON 规范自动校验脚本（组长提供）。

所有同学提交模块代码前，必须运行本脚本验证输出文件符合契约。

用法示例：
    # 校验 Mock 假数据（不检查真实媒体文件是否存在）
    python scripts/validate.py --clips mocks/clips_index.mock.json --timeline mocks/timeline.mock.json

    # 联调阶段：严格校验 JSON + 检查所有引用的素材/音频文件是否存在且时长匹配
    python scripts/validate.py --clips work/clips_index.json --timeline work/timeline.json --check-files
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

# 确保可以直接以 `python scripts/validate.py` 运行并导入 src.schema
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from pydantic import ValidationError  # noqa: E402
from src.schema import BriefConfig, ClipsIndex, Timeline  # noqa: E402


def probe_duration(media_path: Path) -> float:
    """调用 ffprobe 读取音视频真实时长（秒）。"""
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "format=duration",
        "-of",
        "default=noprint_wrappers=1:nokey=1",
        str(media_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=True)
    return float(res.stdout.strip())


def resolve_path(raw_path: str) -> Path:
    p = Path(raw_path)
    return p if p.is_absolute() else (PROJECT_ROOT / p)


def validate_brief(path: Path) -> bool:
    print(f"\n[校验] brief.json -> {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        brief = BriefConfig.model_validate(data)
        print(f"  [PASS] 主题: {brief.topic} | 卖点数: {len(brief.selling_points)} | 目标时长: {brief.target_duration_sec}s")
        return True
    except (OSError, json.JSONDecodeError, ValidationError) as exc:
        print(f"  [FAIL] brief.json 校验失败:\n{exc}")
        return False


def validate_clips_index(path: Path, check_files: bool = False) -> tuple[bool, ClipsIndex | None]:
    print(f"\n[校验] clips_index.json -> {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        index = ClipsIndex.model_validate(data)
    except (OSError, json.JSONDecodeError, ValidationError) as exc:
        print(f"  [FAIL] clips_index.json 结构校验失败:\n{exc}")
        return False, None

    ok = True
    warnings: list[str] = []

    for clip in index.clips:
        # 禁止写入绝对路径
        if Path(clip.path).is_absolute():
            print(f"  [FAIL] {clip.clip_id}: 禁止使用绝对路径 -> {clip.path}")
            ok = False

        if not clip.highlights:
            warnings.append(f"{clip.clip_id} 未标注任何 highlights 高光片段，模块 2 选镜质量可能下降")

        if check_files:
            full_path = resolve_path(clip.path)
            if not full_path.exists():
                print(f"  [FAIL] {clip.clip_id}: 文件不存在 -> {full_path}")
                ok = False
            else:
                try:
                    real_dur = probe_duration(full_path)
                    if abs(real_dur - clip.duration) > 0.3:
                        print(
                            f"  [FAIL] {clip.clip_id}: 声明时长 {clip.duration}s 与文件实际时长 "
                            f"{real_dur:.2f}s 偏差过大"
                        )
                        ok = False
                except Exception as exc:
                    print(f"  [FAIL] {clip.clip_id}: ffprobe 读取失败 -> {exc}")
                    ok = False

    for w in warnings:
        print(f"  [WARN] {w}")

    if ok:
        print(f"  [PASS] clips_index.json 校验通过（共 {len(index.clips)} 段素材）")
    return ok, index


def validate_timeline(
    path: Path,
    clips_index: ClipsIndex | None = None,
    check_files: bool = False,
) -> bool:
    print(f"\n[校验] timeline.json -> {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        tl = Timeline.model_validate(data)
    except (OSError, json.JSONDecodeError, ValidationError) as exc:
        print(f"  [FAIL] timeline.json 结构校验失败:\n{exc}")
        return False

    ok = True
    warnings: list[str] = []
    clip_map = {c.clip_id: c for c in clips_index.clips} if clips_index else {}

    # 1. 校验路径规范与素材越界
    if Path(tl.audio.voice_track).is_absolute():
        print(f"  [FAIL] audio.voice_track 禁止使用绝对路径 -> {tl.audio.voice_track}")
        ok = False

    for seg in tl.video_segments:
        if Path(seg.clip_path).is_absolute():
            print(f"  [FAIL] seg_id={seg.seg_id}: clip_path 禁止使用绝对路径 -> {seg.clip_path}")
            ok = False
        if clip_map:
            if seg.clip_id not in clip_map:
                print(f"  [FAIL] seg_id={seg.seg_id}: 引用了不存在的 clip_id '{seg.clip_id}'")
                ok = False
            else:
                clip_dur = clip_map[seg.clip_id].duration
                if seg.src_end > clip_dur + 0.05:
                    print(
                        f"  [FAIL] seg_id={seg.seg_id}: src_end ({seg.src_end}s) "
                        f"超出素材 {seg.clip_id} 总时长 ({clip_dur}s)"
                    )
                    ok = False
        if check_files:
            clip_full = resolve_path(seg.clip_path)
            if not clip_full.exists():
                print(f"  [FAIL] seg_id={seg.seg_id}: 素材文件不存在 -> {clip_full}")
                ok = False

    # 2. 校验字幕高亮词是否确实出现在字幕文本中
    for idx, sub in enumerate(tl.subtitles):
        for kw in sub.highlights:
            if kw not in sub.text:
                warnings.append(f"字幕[{idx}] 的高亮关键词 '{kw}' 未出现在文本 '{sub.text}' 中")
        if len(sub.text) > 18:
            warnings.append(f"字幕[{idx}] 长度达 {len(sub.text)} 字，竖屏单行可能换行过密: '{sub.text}'")

    # 3. 检查音频文件存在性与时长对齐
    if check_files:
        voice_full = resolve_path(tl.audio.voice_track)
        if not voice_full.exists():
            print(f"  [FAIL] 主配音文件不存在 -> {voice_full}")
            ok = False
        else:
            try:
                voice_dur = probe_duration(voice_full)
                if abs(voice_dur - tl.meta.total_duration) > 0.25:
                    print(
                        f"  [FAIL] voice_track 实际时长 ({voice_dur:.2f}s) 与 "
                        f"meta.total_duration ({tl.meta.total_duration:.2f}s) 误差超过 0.25s"
                    )
                    ok = False
            except Exception as exc:
                print(f"  [FAIL] 读取主配音时长失败 -> {exc}")
                ok = False

        if tl.audio.bgm_track:
            bgm_full = resolve_path(tl.audio.bgm_track)
            if not bgm_full.exists():
                print(f"  [FAIL] BGM 文件不存在 -> {bgm_full}")
                ok = False

    for w in warnings:
        print(f"  [WARN] {w}")

    if ok:
        print(
            f"  [PASS] timeline.json 校验通过（总时长 {tl.meta.total_duration:.2f}s | "
            f"{len(tl.video_segments)} 段画面 | {len(tl.subtitles)} 条字幕）"
        )
    return ok


def main() -> int:
    parser = argparse.ArgumentParser(description="douyin_auto_cut 标准 JSON 规范校验器")
    parser.add_argument("--brief", type=Path, help="待校验的 brief.json 路径")
    parser.add_argument("--clips", type=Path, help="待校验的 clips_index.json 路径")
    parser.add_argument("--timeline", type=Path, help="待校验的 timeline.json 路径")
    parser.add_argument(
        "--check-files",
        action="store_true",
        help="严格模式：检查所有引用的视频/音频文件是否存在并核对实际时长",
    )
    args = parser.parse_args()

    if not any([args.brief, args.clips, args.timeline]):
        parser.print_help()
        return 2

    all_ok = True
    clips_index: ClipsIndex | None = None

    if args.brief:
        all_ok &= validate_brief(args.brief)
    if args.clips:
        clips_ok, clips_index = validate_clips_index(args.clips, check_files=args.check_files)
        all_ok &= clips_ok
    if args.timeline:
        all_ok &= validate_timeline(args.timeline, clips_index=clips_index, check_files=args.check_files)

    print("\n" + ("=" * 50))
    if all_ok:
        print("全部校验通过 [ALL PASSED]")
        return 0
    print("校验未通过，请根据上述 [FAIL] 项修复后再提交 [FAILED]")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
