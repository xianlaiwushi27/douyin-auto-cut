"""
douyin_auto_cut 总流水线入口（组长提供）。

串联执行：Step 0 (标准化) -> Step 1 (看片建档) -> Step 2 (编剧配音) -> Step 3 (FFmpeg 渲染)，
并在模块交接处自动触发 scripts/validate.py 校验，防止脏数据向下游扩散。

常用命令：
    # 跑完整流水线（0 -> 3）
    python main.py --input input --brief mocks/brief.example.json --output output/final.mp4

    # 仅跑 Step 0 手机素材标准化
    python main.py --start-step 0 --end-step 0 --input input

    # 仅测试 Step 3 渲染（直接指定自定义或手动微调过的 timeline.json）
    python main.py --start-step 3 --end-step 3 --timeline work/timeline.json --output output/final.mp4
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from scripts.validate import validate_clips_index, validate_timeline
from src.step0_normalize import run_step0
from src.step1_index_clips import run_step1
from src.step2_plan_and_tts import run_step2
from src.step3_render_ffmpeg import run_step3


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="抖音自动化短视频生成总流水线 (v0.1)")
    parser.add_argument("--input", type=Path, default=Path("input"), help="原始手机视频目录")
    parser.add_argument("--brief", type=Path, default=Path("mocks/brief.example.json"), help="业务卖点配置 JSON")
    parser.add_argument("--bgm", type=Path, default=None, help="背景音乐路径（可选，相对路径）")
    parser.add_argument("--work-dir", type=Path, default=Path("work"), help="中间文件目录")
    parser.add_argument("--timeline", type=Path, default=None, help="自定义 timeline.json（仅在 start-step=3 时生效）")
    parser.add_argument("--output", type=Path, default=Path("output/final.mp4"), help="最终输出成片路径")
    parser.add_argument("--start-step", type=int, choices=[0, 1, 2, 3], default=0, help="起始步骤（默认 0）")
    parser.add_argument("--end-step", type=int, choices=[0, 1, 2, 3], default=3, help="结束步骤（默认 3）")
    parser.add_argument("--skip-validate", action="store_true", help="跳过步骤间自动校验（不建议）")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.start_step > args.end_step:
        print("[ERROR] --start-step 不能大于 --end-step", file=sys.stderr)
        return 2

    normalized_dir = args.work_dir / "normalized"
    audio_dir = args.work_dir / "audio"
    clips_index_path = args.work_dir / "clips_index.json"
    timeline_path = args.timeline or (args.work_dir / "timeline.json")

    try:
        # Step 0: 手机素材标准化
        if args.start_step <= 0 <= args.end_step:
            print("\n=== Running Step 0: 素材标准化转码 ===")
            run_step0(args.input, normalized_dir)

        # Step 1: 多模态看片建档
        clips_index_obj = None
        if args.start_step <= 1 <= args.end_step:
            print("\n=== Running Step 1: 多模态素材建档 ===")
            run_step1(normalized_dir, clips_index_path)
            if not args.skip_validate:
                ok, clips_index_obj = validate_clips_index(clips_index_path, check_files=True)
                if not ok:
                    print("[ABORT] Step 1 输出未通过校验，流水线中止。", file=sys.stderr)
                    return 1

        # Step 2: 脚本编排与配音对齐
        if args.start_step <= 2 <= args.end_step:
            print("\n=== Running Step 2: 脚本编排与配音对齐 ===")
            run_step2(
                clips_index_path=clips_index_path,
                brief_path=args.brief,
                audio_dir=audio_dir,
                output_json=timeline_path,
                bgm_path=args.bgm,
            )
            if not args.skip_validate:
                ok = validate_timeline(timeline_path, clips_index=clips_index_obj, check_files=True)
                if not ok:
                    print("[ABORT] Step 2 输出未通过校验，流水线中止。", file=sys.stderr)
                    return 1

        # Step 3: FFmpeg 渲染与字幕烧录
        if args.start_step <= 3 <= args.end_step:
            print("\n=== Running Step 3: FFmpeg 渲染与字幕烧录 ===")
            if not args.skip_validate and args.start_step == 3:
                ok = validate_timeline(timeline_path, check_files=True)
                if not ok:
                    print("[ABORT] 输入 timeline.json 未通过校验，渲染中止。", file=sys.stderr)
                    return 1
            run_step3(timeline_path, args.output)
            print(f"\n[DONE] 成片已导出: {args.output}")

        return 0
    except Exception as exc:
        print(f"\n[PIPELINE ERROR] {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
