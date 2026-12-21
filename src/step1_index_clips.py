"""
Step 1（模块 1）：多模态看片与素材建档。

流程：
1. 读取 Step 0 生成的 work/normalized/manifest.json；
2. 对每段标准化视频按时间均匀抽取 4~8 张带时间戳的关键帧（内存中完成，无临时垃圾文件）；
3. 调用多模态大模型（支持通义千问 / 豆包 / OpenAI 兼容接口 与 Gemini）生成画面描述、景别与高光时间段；
4. 执行防幻觉时间边界清洗与 Pydantic 严格校验，输出 work/clips_index.json。

用法：
    python -m src.step1_index_clips --normalized-dir work/normalized --output work/clips_index.json
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

from src.llm_client import call_vlm_json
from src.schema import ClipRecord, ClipsIndex, HighlightSegment

VALID_SHOT_TYPES = {"wide", "medium", "closeup", "action"}


def load_manifest(normalized_dir: Path) -> list[dict]:
    """读取 Step 0 生成的 manifest.json。"""
    manifest_path = normalized_dir / "manifest.json"
    if not manifest_path.exists():
        raise FileNotFoundError(
            f"未找到 {manifest_path}，请先运行 Step 0: python -m src.step0_normalize"
        )
    data = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    return data["clips"]


def extract_keyframes_jpeg(
    video_path: Path,
    duration: float,
    max_frames: int = 6,
) -> list[tuple[float, bytes]]:
    """
    从单段视频中均匀抽取关键帧（JPEG 字节流，高度缩至 512px 以兼顾清晰度与低 Token 成本）。
    返回 [(timestamp_sec, jpeg_bytes), ...]。
    """
    if duration <= 1.2:
        timestamps = [round(duration / 2.0, 2)]
    else:
        num = max(3, min(max_frames, int(round(duration))))
        # 避开首尾极边缘帧
        margin = min(0.3, duration * 0.08)
        span = max(0.2, duration - 2 * margin)
        timestamps = [
            round(margin + span * i / (num - 1), 2)
            for i in range(num)
        ]

    frames: list[tuple[float, bytes]] = []
    for ts in timestamps:
        cmd = [
            "ffmpeg",
            "-v",
            "error",
            "-ss",
            f"{ts:.2f}",
            "-i",
            str(video_path),
            "-frames:v",
            "1",
            "-vf",
            "scale=-2:512",
            "-q:v",
            "4",
            "-f",
            "image2pipe",
            "-vcodec",
            "mjpeg",
            "pipe:1",
        ]
        proc = subprocess.run(cmd, capture_output=True)
        if proc.returncode == 0 and proc.stdout:
            frames.append((ts, proc.stdout))

    if not frames:
        raise RuntimeError(f"无法从视频中抽取关键帧: {video_path}")
    return frames


def sanitize_clip_analysis(raw: dict, clip_meta: dict) -> ClipRecord:
    """对多模态模型的原始 JSON 输出做严格防幻觉清洗并构建 ClipRecord。"""
    duration = float(clip_meta["duration"])

    shot_type = str(raw.get("shot_type", "medium")).strip().lower()
    if shot_type not in VALID_SHOT_TYPES:
        shot_type = "medium"

    summary = str(raw.get("summary") or "").strip() or f"实拍素材片段（{clip_meta['clip_id']}）"

    raw_tags = raw.get("tags") or []
    tags = [str(t).strip() for t in raw_tags if str(t).strip()][:6]

    try:
        quality_score = float(raw.get("quality_score", 7.5))
    except (TypeError, ValueError):
        quality_score = 7.5
    quality_score = round(max(0.0, min(10.0, quality_score)), 2)

    highlights: list[HighlightSegment] = []
    for item in raw.get("highlights") or []:
        if not isinstance(item, dict):
            continue
        try:
            start = float(item.get("start", 0.0))
            end = float(item.get("end", duration))
            score = float(item.get("score", quality_score))
        except (TypeError, ValueError):
            continue

        start = max(0.0, min(start, max(0.0, duration - 1.0)))
        end = max(start + 1.0, min(end, duration))
        if end > duration:
            start = max(0.0, duration - 1.0)
            end = duration
        if (end - start) < 1.0:
            continue

        desc = str(item.get("desc") or "").strip() or summary
        highlights.append(
            HighlightSegment(
                start=round(start, 2),
                end=round(end, 2),
                desc=desc,
                score=round(max(0.0, min(10.0, score)), 2),
            )
        )

    # 按评分降序排列；若全部非法则自动生成安全兜底区间
    highlights.sort(key=lambda h: h.score, reverse=True)
    if not highlights and duration >= 1.0:
        margin = min(0.4, max(0.0, (duration - 1.2) / 2.0))
        fb_start = round(margin, 2)
        fb_end = round(max(fb_start + 1.0, duration - margin), 2)
        fb_end = min(fb_end, round(duration, 2))
        highlights.append(
            HighlightSegment(
                start=fb_start,
                end=fb_end,
                desc=summary,
                score=quality_score,
            )
        )

    return ClipRecord(
        clip_id=clip_meta["clip_id"],
        path=clip_meta["path"],
        duration=round(duration, 3),
        width=int(clip_meta.get("width", 1080)),
        height=int(clip_meta.get("height", 1920)),
        fps=float(clip_meta.get("fps", 30.0)),
        shot_type=shot_type,
        summary=summary,
        tags=tags,
        quality_score=quality_score,
        highlights=highlights[:3],
    )


def run_step1(
    normalized_dir: Path,
    output_json: Path,
    prompt_path: Path = Path("prompts/analyze_clip.txt"),
    skip_existing: bool = True,
) -> ClipsIndex:
    """对标准化视频目录执行多模态画面理解并生成 clips_index.json。"""
    manifest_clips = load_manifest(normalized_dir)
    system_prompt_tpl = prompt_path.read_text(encoding="utf-8")

    # 读取已有缓存（避免重复分析同一批素材浪费 Token）
    existing_map: dict[str, ClipRecord] = {}
    if skip_existing and output_json.exists():
        try:
            old_index = ClipsIndex.model_validate(json.loads(output_json.read_text(encoding="utf-8-sig")))
            existing_map = {c.clip_id: c for c in old_index.clips}
        except Exception:
            existing_map = {}

    records: list[ClipRecord] = []
    total = len(manifest_clips)
    print(f"[Step 1] 开始多模态建档，共 {total} 段标准化素材...")

    for idx, clip_meta in enumerate(manifest_clips, start=1):
        clip_id = clip_meta["clip_id"]
        clip_path = Path(clip_meta["path"])
        duration = float(clip_meta["duration"])

        if (
            skip_existing
            and clip_id in existing_map
            and abs(existing_map[clip_id].duration - duration) < 0.1
        ):
            print(f"  ({idx}/{total}) {clip_id} 命中已有建档缓存，跳过 API 调用")
            records.append(existing_map[clip_id])
            continue

        print(f"  ({idx}/{total}) 正在抽帧并分析 {clip_id} ({duration:.1f}s) ...")
        frames = extract_keyframes_jpeg(clip_path, duration=duration)
        ts_desc = ", ".join(f"第{i + 1}张={ts:.2f}s" for i, (ts, _) in enumerate(frames))

        system_prompt = system_prompt_tpl.replace("{{duration}}", f"{duration:.2f}")
        user_text = (
            f"素材编号：{clip_id}，总时长：{duration:.2f} 秒。\n"
            f"以下按时间顺序提供了 {len(frames)} 张均匀抽取的关键帧，对应时间点分别为：{ts_desc}。\n"
            f"请结合这些画面严格按 JSON 格式返回分析结果。"
        )
        raw = call_vlm_json(
            system_prompt=system_prompt,
            user_text=user_text,
            image_jpegs=[img for _, img in frames],
        )
        record = sanitize_clip_analysis(raw, clip_meta)
        records.append(record)
        print(f"      -> [{record.shot_type} | {record.quality_score}分] {record.summary}")

    index = ClipsIndex(
        version="1.0",
        normalized_dir=normalized_dir.as_posix(),
        clips=records,
    )
    output_json.parent.mkdir(parents=True, exist_ok=True)
    output_json.write_text(
        json.dumps(index.model_dump(), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"[Step 1] 完成！素材索引已写入: {output_json}")
    return index


def main() -> int:
    parser = argparse.ArgumentParser(description="Step 1: 多模态看片与素材建档")
    parser.add_argument(
        "--normalized-dir",
        type=Path,
        default=Path("work/normalized"),
        help="Step 0 输出的标准化素材目录",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("work/clips_index.json"),
        help="输出的 clips_index.json 路径",
    )
    parser.add_argument(
        "--prompt",
        type=Path,
        default=Path("prompts/analyze_clip.txt"),
        help="画面理解 Prompt 路径",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="忽略已有缓存，强制重新分析全部素材",
    )
    args = parser.parse_args()

    try:
        run_step1(
            args.normalized_dir,
            args.output,
            prompt_path=args.prompt,
            skip_existing=not args.force,
        )
        return 0
    except Exception as exc:
        print(f"[Step 1 ERROR] {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
