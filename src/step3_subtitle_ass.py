"""
Step 3A（模块 3）：将 timeline.json 中的字幕转为 ASS 动态高亮字幕文件。

核心特性：
1. 自动从 assets/fonts/ 中的 .ttf/.otf 文件头解析真实字体族名，放进任何免费商用字体即刻生效；
2. 严格遵循抖音 1080x1920 竖屏安全区（避开右侧点赞收藏栏与底部标题/进度条）；
3. 支持两种对标风格：
   - bottom_clean（底部简洁白字黑描边）
   - lower_center_highlight（中偏下大号加粗白字黑描边 + 关键词放大 122% 标亮黄色）
4. 长句自动智能软换行（不截断高亮关键词）。
"""

from __future__ import annotations

import re
import struct
from pathlib import Path

from src.schema import Timeline

FONT_EXTENSIONS = {".ttf", ".otf"}


def read_ttf_family_name(font_path: Path) -> str | None:
    """纯 Python 解析 TTF/OTF 字体文件内部 name 表，读取 Font Family Name (nameID=1)。"""
    try:
        data = font_path.read_bytes()
        if len(data) < 12:
            return None
        num_tables = struct.unpack(">H", data[4:6])[0]
        name_offset = None
        for i in range(num_tables):
            rec_off = 12 + i * 16
            if rec_off + 16 > len(data):
                break
            tag = data[rec_off : rec_off + 4]
            if tag == b"name":
                name_offset = struct.unpack(">I", data[rec_off + 8 : rec_off + 12])[0]
                break
        if name_offset is None or name_offset + 6 > len(data):
            return None

        _, count, string_offset = struct.unpack(">HHH", data[name_offset : name_offset + 6])
        storage_start = name_offset + string_offset

        fallback_name: str | None = None
        for i in range(count):
            rec = name_offset + 6 + i * 12
            if rec + 12 > len(data):
                break
            platform_id, encoding_id, lang_id, name_id, length, offset = struct.unpack(
                ">HHHHHH", data[rec : rec + 12]
            )
            if name_id != 1:
                continue
            str_start = storage_start + offset
            str_end = str_start + length
            if str_end > len(data):
                continue
            raw = data[str_start:str_end]
            # 优先 Windows Unicode (platform=3, enc=1) 英文族名（libass 匹配最稳）
            if platform_id == 3 and encoding_id in (1, 10):
                decoded = raw.decode("utf-16-be", errors="ignore").strip()
                if decoded:
                    if lang_id == 0x0409:
                        return decoded
                    fallback_name = fallback_name or decoded
            elif platform_id == 1 and encoding_id == 0:
                decoded = raw.decode("latin-1", errors="ignore").strip()
                if decoded:
                    fallback_name = fallback_name or decoded
        return fallback_name
    except Exception:
        return None


def resolve_font_name(font_dir: Path, explicit_font_name: str | None = None) -> tuple[str, Path | None]:
    """自动发现 assets/fonts/ 下的字体文件并读取其内部族名；若为空则回退系统字体并提示。"""
    if font_dir.exists():
        fonts = sorted(
            p for p in font_dir.iterdir()
            if p.is_file() and p.suffix.lower() in FONT_EXTENSIONS
        )
        if fonts:
            chosen = fonts[0]
            family = explicit_font_name or read_ttf_family_name(chosen) or chosen.stem
            return family, chosen

    fallback = explicit_font_name or "Microsoft YaHei"
    print(
        f"[Step 3 WARN] {font_dir} 下未放入 .ttf/.otf 免费商用字体，暂时回退系统字体 '{fallback}'；"
        "商业发布前请按 assets/fonts/README.txt 放入免费商用字体。"
    )
    return fallback, None


def format_ass_time(sec: float) -> str:
    """将秒数格式化为 ASS 时间戳 H:MM:SS.cc。"""
    total_cs = max(0, int(round(sec * 100)))
    cs = total_cs % 100
    total_s = total_cs // 100
    s = total_s % 60
    total_m = total_s // 60
    m = total_m % 60
    h = total_m // 60
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def escape_ass_text(text: str) -> str:
    return text.replace("\\", "\\\\").replace("{", "\\{").replace("}", "\\}")


def clean_subtitle_display_text(text: str) -> str:
    """去除抖音字幕行尾显得死板的句号/逗号等标点（保留感叹号与问号）。"""
    cleaned = text.strip()
    cleaned = cleaned.rstrip("。，、；,.")
    return cleaned or text.strip()


def smart_wrap_text(text: str, highlights: list[str], max_chars_per_line: int = 13) -> str:
    """若单句超过 max_chars_per_line 字，在标点或中点插入 ASS 换行符 \\N（避免截断高亮词）。"""
    text = clean_subtitle_display_text(text)
    if len(text) <= max_chars_per_line:
        return text

    mid = len(text) // 2
    # 找出所有高亮词占据的区间，禁止在区间内部切分
    protected: list[tuple[int, int]] = []
    for kw in highlights:
        if not kw:
            continue
        start_idx = 0
        while True:
            pos = text.find(kw, start_idx)
            if pos == -1:
                break
            protected.append((pos, pos + len(kw)))
            start_idx = pos + len(kw)

    def is_safe_split(idx: int) -> bool:
        return all(not (a < idx < b) for a, b in protected)

    # 优先在靠近中点的标点处换行
    puncts = set("，。！？、；： ")
    best_idx = None
    best_dist = 999
    for idx in range(4, len(text) - 3):
        if text[idx - 1] in puncts and is_safe_split(idx):
            dist = abs(idx - mid)
            if dist < best_dist:
                best_dist = dist
                best_idx = idx

    if best_idx is None:
        # 在中点附近找最近的安全切分点
        for offset in range(0, len(text)):
            for cand in (mid + offset, mid - offset):
                if 4 <= cand <= len(text) - 3 and is_safe_split(cand):
                    best_idx = cand
                    break
            if best_idx is not None:
                break

    if best_idx is None:
        return text
    left = text[:best_idx].rstrip("，。、；, ")
    right = text[best_idx:].lstrip("，。、；, ").rstrip("。，、；,.")
    return f"{left}\n{right}"


def apply_keyword_highlights(text_with_newlines: str, highlights: list[str]) -> str:
    """将命中的关键词替换为 ASS 亮黄放大内联样式（单遍正则防嵌套污染）。"""
    lines = text_with_newlines.split("\n")
    valid_kws = sorted({k for k in highlights if k}, key=len, reverse=True)

    if not valid_kws:
        return r"\N".join(escape_ass_text(line) for line in lines)

    pattern = re.compile("|".join(re.escape(k) for k in valid_kws))

    def _stylize_line(line: str) -> str:
        parts: list[str] = []
        last_end = 0
        for m in pattern.finditer(line):
            if m.start() > last_end:
                parts.append(escape_ass_text(line[last_end : m.start()]))
            kw_esc = escape_ass_text(m.group(0))
            # 亮黄色 (RGB #FFD700 -> ASS BGR &H0000D7FF) + 122% 放大强调
            parts.append(r"{\fscx122\fscy122\c&H0000D7FF&}" + kw_esc + r"{\r}")
            last_end = m.end()
        if last_end < len(line):
            parts.append(escape_ass_text(line[last_end:]))
        return "".join(parts)

    return r"\N".join(_stylize_line(line) for line in lines)


def generate_ass_subtitles(
    timeline: Timeline,
    output_ass: Path,
    font_dir: Path = Path("assets/fonts"),
    font_name: str | None = None,
) -> Path:
    """根据 timeline.subtitles 生成 ASS 动态高亮字幕文件。"""
    resolved_font, font_file = resolve_font_name(font_dir, explicit_font_name=font_name)
    if font_file:
        print(f"[Step 3] 已加载字体: {font_file.name} (族名: {resolved_font})")

    w = timeline.meta.width
    h = timeline.meta.height

    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {w}
PlayResY: {h}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: BottomClean,{resolved_font},54,&H00FFFFFF,&H000000FF,&H00000000,&H80000000,-1,0,0,0,100,100,1,0,1,3.5,1.5,2,80,170,370,1
Style: LowerCenterHighlight,{resolved_font},70,&H00FFFFFF,&H000000FF,&H00000000,&H90000000,-1,0,0,0,100,100,1,0,1,5.0,2.0,2,80,170,520,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""

    events: list[str] = []
    for sub in timeline.subtitles:
        start_str = format_ass_time(sub.start)
        end_str = format_ass_time(sub.end)

        if sub.style == "bottom_clean":
            style_name = "BottomClean"
            wrapped = smart_wrap_text(sub.text, [], max_chars_per_line=16)
            formatted_text = apply_keyword_highlights(wrapped, [])
        else:
            style_name = "LowerCenterHighlight"
            wrapped = smart_wrap_text(sub.text, sub.highlights, max_chars_per_line=13)
            formatted_text = apply_keyword_highlights(wrapped, sub.highlights)

        events.append(
            f"Dialogue: 0,{start_str},{end_str},{style_name},,0,0,0,,{formatted_text}"
        )

    output_ass.parent.mkdir(parents=True, exist_ok=True)
    output_ass.write_text(header + "\n".join(events) + "\n", encoding="utf-8")
    return output_ass
