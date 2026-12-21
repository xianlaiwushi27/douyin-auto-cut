"""
Step 2（模块 2）：脚本编排、词画对齐与 TTS 配音时间轴生成。

流程：
1. 读取 clips_index.json 与 brief.json；
2. 调用大模型按 prompts/plan_montage.txt 生成接地气的抖音口语短句脚本与镜头绑定；
3. 支持可插拔 TTS 引擎（.env 中通过 TTS_PROVIDER 切换）：
   - minimax（推荐）：MiniMax T2A v2 **整段一口气连贯合成**（speech-2.8-hd + <#pause#> 自然气口 +
     subtitle_enable 原生毫秒级时间戳），保留完整的真人抑扬顿挫与呼吸感；
   - edge_tts（免费兜底）：微软 Edge 神经语音逐句合成；
4. 按真实音频时长反推画面截取区间（整句锁定主素材防提前串镜），保证音画 0 漂移；
5. 自动查找 assets/bgm/ 下的背景音乐，输出严格校验通过的 work/timeline.json。

用法：
    python -m src.step2_plan_and_tts --clips work/clips_index.json --brief brief.json --output work/timeline.json
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from dotenv import load_dotenv

from src.llm_client import call_llm_json
from src.schema import (
    AudioConfig,
    BriefConfig,
    ClipRecord,
    ClipsIndex,
    SubtitleItem,
    Timeline,
    TimelineMeta,
    VideoSegment,
)

load_dotenv()

BGM_EXTENSIONS = {".mp3", ".wav", ".m4a", ".aac", ".flac"}


def probe_audio_duration(audio_path: Path) -> float:
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "format=duration",
        "-of",
        "default=noprint_wrappers=1:nokey=1",
        str(audio_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=True)
    return float(res.stdout.strip())


async def _synthesize_edge_tts(text: str, out_mp3: Path, voice: str, rate: str) -> None:
    import edge_tts

    communicate = edge_tts.Communicate(text=text, voice=voice, rate=rate)
    await communicate.save(str(out_mp3))


def _align_minimax_subtitles(
    sentences: list[str],
    raw_subs: list[dict],
    total_duration: float,
    pause_tag: str,
) -> list[tuple[float, float]]:
    """
    将 MiniMax 返回的 subtitle_file 毫秒时间戳精确映射回每一句原始台词。
    1. 若返回段数与原句数 1:1 对应，直接采用毫秒时间戳；
    2. 若出现合并/拆分，按字符起止区间插值对齐；
    3. 极端情况无时间戳时按字数比例兜底。
    """
    n = len(sentences)
    if len(raw_subs) == n:
        spans: list[tuple[float, float]] = []
        for idx, sub in enumerate(raw_subs):
            t0 = max(0.0, round(float(sub.get("time_begin", 0.0)) / 1000.0, 3))
            t1 = min(total_duration, round(float(sub.get("time_end", total_duration * 1000.0)) / 1000.0, 3))
            if idx > 0 and t0 < spans[-1][1]:
                t0 = spans[-1][1]
            if t1 <= t0:
                t1 = min(total_duration, round(t0 + 0.3, 3))
            spans.append((t0, t1))
        return spans

    # 兜底：基于字符位置线性映射（仍严格保证单调不重叠）
    joined = pause_tag.join(sentences)
    total_chars = max(1, sum(len(s) for s in sentences))
    spans = []
    cursor = 0.0
    if raw_subs:
        t_start_all = max(0.0, float(raw_subs[0].get("time_begin", 0.0)) / 1000.0)
        t_end_all = min(total_duration, float(raw_subs[-1].get("time_end", total_duration * 1000.0)) / 1000.0)
        usable = max(0.5, t_end_all - t_start_all)
        cursor = t_start_all
    else:
        usable = total_duration

    _ = joined
    for idx, sent in enumerate(sentences):
        share = usable * (len(sent) / total_chars)
        t0 = round(cursor, 3)
        t1 = round(min(total_duration, cursor + max(0.25, share)), 3)
        if idx == n - 1:
            t1 = total_duration
        if t1 <= t0:
            t1 = min(total_duration, round(t0 + 0.2, 3))
        spans.append((t0, t1))
        cursor = t1
    return spans


def _synthesize_minimax_whole_script(
    sentences: list[str],
    audio_dir: Path,
    model: str,
    voice_id: str,
    speed: float = 1.06,
    emotion: str = "happy",
    pause_sec: float = 0.12,
    vol: float = 1.0,
    pitch: int = 0,
    max_retries: int = 2,
) -> tuple[Path, list[tuple[float, float]], float]:
    """
    使用 MiniMax T2A v2 整段一口气合成整篇口播（保留完整上下文抑扬顿挫与呼吸感），
    并通过 <#pause#> + subtitle_enable=True 获取每句精确毫秒时间戳。
    """
    api_key = (os.getenv("MINIMAX_API_KEY") or "").strip()
    if not api_key or api_key.startswith("your_"):
        raise RuntimeError("缺少有效的 MINIMAX_API_KEY，请在本地 .env 中配置后重试。")

    base_url = (os.getenv("MINIMAX_BASE_URL") or "https://api.minimaxi.com").rstrip("/")
    url = f"{base_url}/v1/t2a_v2"
    group_id = (os.getenv("MINIMAX_GROUP_ID") or "").strip()
    if group_id:
        url += f"?GroupId={group_id}"

    # 用 MiniMax 原生短停顿标签连接，既自然换气又能让 subtitle_file 按句精准切分
    effective_pause = max(0.05, min(0.5, pause_sec))
    pause_tag = f"<#{effective_pause:.2f}#>"
    full_text = pause_tag.join(sentences)

    voice_setting: dict = {
        "voice_id": voice_id,
        "speed": speed,
        "vol": vol,
        "pitch": pitch,
    }
    if emotion:
        voice_setting["emotion"] = emotion

    payload = {
        "model": model,
        "text": full_text,
        "stream": False,
        "subtitle_enable": True,
        "voice_setting": voice_setting,
        "audio_setting": {
            "sample_rate": 32000,
            "bitrate": 128000,
            "format": "mp3",
            "channel": 1,
        },
    }
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key}",
    }

    data: dict | None = None
    last_err: Exception | None = None
    for attempt in range(max_retries + 1):
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=90) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")
            last_err = RuntimeError(f"MiniMax TTS HTTP {exc.code}: {err_body[:400]}")
            if exc.code in {429, 500, 502, 503, 504} and attempt < max_retries:
                time.sleep(2.0 * (attempt + 1))
                continue
            raise last_err from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            last_err = RuntimeError(f"MiniMax TTS 网络请求失败: {exc}")
            if attempt < max_retries:
                time.sleep(2.0 * (attempt + 1))
                continue
            raise last_err from exc

        base_resp = data.get("base_resp") or {}
        status_code = base_resp.get("status_code", 0)
        if status_code != 0:
            msg = base_resp.get("status_msg") or json.dumps(base_resp, ensure_ascii=False)
            last_err = RuntimeError(f"MiniMax TTS 返回错误 (code={status_code}): {msg}")
            if status_code in {1002, 1039} and attempt < max_retries:
                time.sleep(2.0 * (attempt + 1))
                continue
            raise last_err
        break

    if not data:
        raise last_err or RuntimeError("MiniMax TTS 合成失败")

    resp_data = data.get("data") or {}
    audio_hex = resp_data.get("audio") or ""
    if not audio_hex:
        raise RuntimeError(f"MiniMax TTS 未返回音频数据: {json.dumps(data, ensure_ascii=False)[:400]}")

    audio_dir.mkdir(parents=True, exist_ok=True)
    raw_mp3 = audio_dir / "voice_raw.mp3"
    raw_mp3.write_bytes(bytes.fromhex(audio_hex))

    voice_track = audio_dir / "voice_track.wav"
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-i",
            str(raw_mp3),
            "-ar",
            "48000",
            "-ac",
            "2",
            "-c:a",
            "pcm_s16le",
            str(voice_track),
        ],
        check=True,
    )
    total_duration = round(probe_audio_duration(voice_track), 3)

    # 拉取 MiniMax 原生时间戳文件
    raw_subs: list[dict] = []
    sub_url = resp_data.get("subtitle_file")
    if sub_url:
        try:
            with urllib.request.urlopen(sub_url, timeout=20) as sr:
                parsed_subs = json.loads(sr.read().decode("utf-8"))
                if isinstance(parsed_subs, list):
                    raw_subs = parsed_subs
        except Exception as exc:
            print(f"[Step 2 WARN] 拉取 MiniMax subtitle_file 失败，改用比例对齐: {exc}")

    sub_spans = _align_minimax_subtitles(sentences, raw_subs, total_duration, pause_tag)
    return voice_track, sub_spans, total_duration


def synthesize_sentences(
    sentences: list[str],
    audio_dir: Path,
    provider: str | None = None,
    voice: str | None = None,
    rate: str | None = None,
    pause_sec: float | None = None,
) -> tuple[Path, list[tuple[float, float]], float]:
    """
    合成主配音并产出每句精确起止时间：
    - minimax：整段一口气合成 + 原生时间戳对齐（自然度最高）
    - edge_tts：逐句合成 + 无损拼接
    """
    tts_provider = (provider or os.getenv("TTS_PROVIDER") or "edge_tts").strip().lower()
    if pause_sec is None:
        try:
            pause_sec = float(os.getenv("TTS_PAUSE_SEC") or "0.12")
        except ValueError:
            pause_sec = 0.12
    pause_sec = max(0.0, min(0.5, pause_sec))

    if tts_provider == "minimax":
        mm_model = (os.getenv("MINIMAX_MODEL") or "speech-2.8-hd").strip()
        mm_voice = (voice or os.getenv("MINIMAX_VOICE_ID") or "Chinese (Mandarin)_Warm_Bestie").strip()
        mm_emotion = (os.getenv("MINIMAX_EMOTION") or "happy").strip()
        try:
            mm_speed = float(os.getenv("MINIMAX_SPEED") or "1.06")
        except ValueError:
            mm_speed = 1.06

        print(
            f"[Step 2] 正在整段一口气合成配音 (MiniMax | {mm_model} | 音色={mm_voice} | "
            f"语速={mm_speed} | 情绪={mm_emotion or '默认'} | 句间气口={pause_sec}s) ..."
        )
        return _synthesize_minimax_whole_script(
            sentences=sentences,
            audio_dir=audio_dir,
            model=mm_model,
            voice_id=mm_voice,
            speed=mm_speed,
            emotion=mm_emotion,
            pause_sec=pause_sec,
        )

    if tts_provider != "edge_tts":
        raise ValueError(f"不支持的 TTS_PROVIDER: {tts_provider}（可选: minimax | edge_tts）")

    edge_voice = (voice or os.getenv("TTS_VOICE") or "zh-CN-XiaoxiaoNeural").strip()
    edge_rate = (rate or os.getenv("TTS_RATE") or "+5%").strip()
    print(f"[Step 2] 正在合成配音 (edge-tts | {edge_voice} | 语速={edge_rate} | 停顿={pause_sec}s) ...")

    audio_dir.mkdir(parents=True, exist_ok=True)
    seg_dir = audio_dir / "segments"
    seg_dir.mkdir(parents=True, exist_ok=True)

    silence_wav = seg_dir / "silence.wav"
    if pause_sec > 0:
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                "anullsrc=r=48000:cl=stereo",
                "-t",
                f"{pause_sec:.3f}",
                "-c:a",
                "pcm_s16le",
                str(silence_wav),
            ],
            check=True,
        )

    concat_files: list[Path] = []
    sub_spans: list[tuple[float, float]] = []
    cursor = 0.0

    for idx, text in enumerate(sentences, start=1):
        mp3_path = seg_dir / f"line_{idx:03d}.mp3"
        wav_path = seg_dir / f"line_{idx:03d}.wav"

        asyncio.run(_synthesize_edge_tts(text, mp3_path, voice=edge_voice, rate=edge_rate))
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-v",
                "error",
                "-i",
                str(mp3_path),
                "-af",
                "silenceremove=start_periods=1:start_silence=0.04:start_threshold=-45dB,areverse,silenceremove=start_periods=1:start_silence=0.05:start_threshold=-45dB,areverse",
                "-ar",
                "48000",
                "-ac",
                "2",
                "-c:a",
                "pcm_s16le",
                str(wav_path),
            ],
            check=True,
        )
        dur = probe_audio_duration(wav_path)
        if dur < 0.2:
            subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-v",
                    "error",
                    "-i",
                    str(mp3_path),
                    "-ar",
                    "48000",
                    "-ac",
                    "2",
                    "-c:a",
                    "pcm_s16le",
                    str(wav_path),
                ],
                check=True,
            )
            dur = probe_audio_duration(wav_path)

        sub_spans.append((round(cursor, 3), round(cursor + dur, 3)))
        concat_files.append(wav_path)
        cursor += dur

        if idx < len(sentences) and pause_sec > 0:
            concat_files.append(silence_wav)
            cursor += pause_sec

    concat_list = seg_dir / "concat_list.txt"
    concat_list.write_text(
        "\n".join(f"file '{p.resolve().as_posix()}'" for p in concat_files),
        encoding="utf-8",
    )
    voice_track = audio_dir / "voice_track.wav"
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(concat_list),
            "-c:a",
            "pcm_s16le",
            str(voice_track),
        ],
        check=True,
    )
    total_duration = round(probe_audio_duration(voice_track), 3)
    if sub_spans and sub_spans[-1][1] > total_duration:
        s0, _ = sub_spans[-1]
        sub_spans[-1] = (s0, total_duration)

    return voice_track, sub_spans, total_duration


def _pick_window_in_clip(
    clip: ClipRecord,
    needed_dur: float,
    preferred_start: float | None = None,
    preferred_end: float | None = None,
) -> tuple[float, float]:
    """在单段素材内挑选长度为 needed_dur 的安全高光窗口，保证不越界。"""
    dur = clip.duration
    actual_len = min(needed_dur, dur)

    if preferred_start is not None and preferred_end is not None and preferred_end > preferred_start:
        center = (preferred_start + preferred_end) / 2.0
    elif clip.highlights:
        hl = clip.highlights[0]
        center = (hl.start + hl.end) / 2.0
    else:
        center = dur / 2.0

    src_start = center - actual_len / 2.0
    src_start = max(0.0, min(src_start, max(0.0, dur - actual_len)))
    src_end = src_start + actual_len
    return round(src_start, 3), round(src_end, 3)


def build_timeline_from_scenes(
    scenes: list[dict],
    clips_index: ClipsIndex,
    brief: BriefConfig,
    voice_track: Path,
    sub_spans: list[tuple[float, float]],
    total_duration: float,
    bgm_path: Path | None,
) -> Timeline:
    """将编剧分镜 + 真实语音时间戳组装为严格无缝衔接的 Timeline 对象。"""
    clip_map = {c.clip_id: c for c in clips_index.clips}
    sorted_clips = sorted(clips_index.clips, key=lambda c: c.quality_score, reverse=True)
    pool_idx = 0

    def next_alt_clip(avoid_id: str | None) -> ClipRecord:
        nonlocal pool_idx
        for _ in range(len(sorted_clips)):
            cand = sorted_clips[pool_idx % len(sorted_clips)]
            pool_idx += 1
            if cand.clip_id != avoid_id or len(sorted_clips) == 1:
                return cand
        return sorted_clips[0]

    video_segments: list[VideoSegment] = []
    subtitles: list[SubtitleItem] = []
    seg_id = 1
    last_clip_id: str | None = None
    dst_cursor = 0.0

    for i, scene in enumerate(scenes):
        sub_start, sub_end = sub_spans[i]
        slot_end = sub_spans[i + 1][0] if (i + 1) < len(sub_spans) else total_duration
        slot_dur = round(slot_end - dst_cursor, 3)

        text = str(scene["spoken_text"]).strip()
        raw_hl = [str(k).strip() for k in (scene.get("highlights") or []) if str(k).strip()]
        valid_hl = [k for k in raw_hl if k in text][:2]
        subtitles.append(
            SubtitleItem(
                start=sub_start,
                end=sub_end,
                text=text,
                highlights=valid_hl,
                style=brief.subtitle_style,
            )
        )

        raw_cid = str(scene.get("clip_id") or "").strip()
        primary_clip = clip_map.get(raw_cid) or next_alt_clip(last_clip_id)
        pref_s = scene.get("preferred_start")
        pref_e = scene.get("preferred_end")
        try:
            pref_s = float(pref_s) if pref_s is not None else None
            pref_e = float(pref_e) if pref_e is not None else None
        except (TypeError, ValueError):
            pref_s, pref_e = None, None

        # 优先让整句台词锁定在对应的主绑定素材内，避免一句话没说完就提前串镜到其他主题；
        # 仅当单句实际时长超出该素材总长时，才自动衔接下一段备选素材补齐。
        remaining = slot_dur
        first_chunk = True
        while remaining > 0.02:
            clip = primary_clip if first_chunk else next_alt_clip(last_clip_id)
            chunk_dur = min(remaining, clip.duration)

            if 0 < (remaining - chunk_dur) < 0.4 and (chunk_dur + (remaining - chunk_dur)) <= clip.duration:
                chunk_dur = remaining

            chunk_dur = round(chunk_dur, 3)
            s_start, s_end = _pick_window_in_clip(
                clip,
                needed_dur=chunk_dur,
                preferred_start=pref_s if first_chunk else None,
                preferred_end=pref_e if first_chunk else None,
            )
            actual_dur = round(s_end - s_start, 3)
            dst_next = round(dst_cursor + actual_dur, 3)

            video_segments.append(
                VideoSegment(
                    seg_id=seg_id,
                    clip_id=clip.clip_id,
                    clip_path=clip.path,
                    src_start=s_start,
                    src_end=s_end,
                    dst_start=round(dst_cursor, 3),
                    dst_end=dst_next,
                )
            )
            seg_id += 1
            last_clip_id = clip.clip_id
            dst_cursor = dst_next
            remaining = round(slot_end - dst_cursor, 3)
            first_chunk = False

    final_total = round(video_segments[-1].dst_end, 3)
    if subtitles and subtitles[-1].end > final_total:
        subtitles[-1].end = final_total

    audio_cfg = AudioConfig(
        voice_track=voice_track.as_posix(),
        bgm_track=bgm_path.as_posix() if bgm_path else None,
        bgm_volume_db=-22.0,
        ducking=True,
        target_lufs=-14.0,
    )
    return Timeline(
        version="1.0",
        meta=TimelineMeta(width=1080, height=1920, fps=30, total_duration=final_total),
        audio=audio_cfg,
        video_segments=video_segments,
        subtitles=subtitles,
    )


def discover_default_bgm(bgm_dir: Path = Path("assets/bgm")) -> Path | None:
    if not bgm_dir.exists():
        return None
    candidates = sorted(
        p for p in bgm_dir.iterdir()
        if p.is_file() and p.suffix.lower() in BGM_EXTENSIONS
    )
    return candidates[0] if candidates else None


def run_step2(
    clips_index_path: Path,
    brief_path: Path,
    audio_dir: Path,
    output_json: Path,
    bgm_path: Path | None = None,
    prompt_path: Path = Path("prompts/plan_montage.txt"),
) -> Timeline:
    """读取素材索引与卖点，生成口播配音与严格对齐的 timeline.json。"""
    clips_index = ClipsIndex.model_validate(json.loads(clips_index_path.read_text(encoding="utf-8-sig")))
    brief = BriefConfig.model_validate(json.loads(brief_path.read_text(encoding="utf-8-sig")))

    system_prompt = prompt_path.read_text(encoding="utf-8").replace(
        "{{target_duration_sec}}", f"{brief.target_duration_sec:.0f}"
    )
    user_payload = {
        "brief": brief.model_dump(),
        "clips_index": clips_index.model_dump(),
    }
    print("[Step 2] 正在调用大模型生成抖音口播脚本与镜头匹配...")
    plan_raw = call_llm_json(
        system_prompt=system_prompt,
        user_text=json.dumps(user_payload, ensure_ascii=False, indent=2),
    )

    scenes = [
        s for s in (plan_raw.get("scenes") or [])
        if isinstance(s, dict) and str(s.get("spoken_text") or "").strip()
    ]
    if not scenes:
        raise RuntimeError(f"大模型未返回有效分镜 scenes:\n{json.dumps(plan_raw, ensure_ascii=False)[:500]}")

    title = str(plan_raw.get("title") or brief.topic).strip()
    output_json.parent.mkdir(parents=True, exist_ok=True)
    (output_json.parent / "suggested_title.txt").write_text(title, encoding="utf-8")
    print(f"[Step 2] 编剧完成，共 {len(scenes)} 句分镜 | 建议标题: {title}")

    sentences = [str(s["spoken_text"]).strip() for s in scenes]
    voice_track, sub_spans, total_duration = synthesize_sentences(
        sentences=sentences,
        audio_dir=audio_dir,
    )
    print(f"[Step 2] 主配音已合成: {voice_track}（总时长 {total_duration:.2f}s）")

    resolved_bgm = bgm_path or discover_default_bgm()
    if resolved_bgm:
        print(f"[Step 2] 已自动挂载背景音乐: {resolved_bgm}")
    else:
        print("[Step 2] 未在 assets/bgm/ 检测到背景音乐，将仅输出人声轨道")

    timeline = build_timeline_from_scenes(
        scenes=scenes,
        clips_index=clips_index,
        brief=brief,
        voice_track=voice_track,
        sub_spans=sub_spans,
        total_duration=total_duration,
        bgm_path=resolved_bgm,
    )
    output_json.write_text(
        json.dumps(timeline.model_dump(), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"[Step 2] 完成！剪辑时间轴已写入: {output_json}")
    return timeline


def main() -> int:
    parser = argparse.ArgumentParser(description="Step 2: 脚本编排与 TTS 时间轴生成")
    parser.add_argument("--clips", type=Path, default=Path("work/clips_index.json"), help="clips_index.json 路径")
    parser.add_argument("--brief", type=Path, default=Path("mocks/brief.example.json"), help="brief.json 卖点配置路径")
    parser.add_argument("--audio-dir", type=Path, default=Path("work/audio"), help="音频输出目录")
    parser.add_argument("--bgm", type=Path, default=None, help="可选：背景音乐路径（相对路径）")
    parser.add_argument("--output", type=Path, default=Path("work/timeline.json"), help="输出的 timeline.json 路径")
    parser.add_argument("--prompt", type=Path, default=Path("prompts/plan_montage.txt"), help="编剧 Prompt 路径")
    args = parser.parse_args()

    try:
        run_step2(
            clips_index_path=args.clips,
            brief_path=args.brief,
            audio_dir=args.audio_dir,
            output_json=args.output,
            bgm_path=args.bgm,
            prompt_path=args.prompt,
        )
        return 0
    except Exception as exc:
        print(f"[Step 2 ERROR] {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
