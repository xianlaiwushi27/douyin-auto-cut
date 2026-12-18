# douyin-auto-cut (Demo v0.1 完整可用版)

基于 Python + FFmpeg + 多模态大模型的**自动化抖音竖屏短视频生成工具**。
往 `input/` 放入手机实拍视频素材、写好卖点配置与 API Key，**一条命令自动完成**：
`手机素材标准化转码 → AI 看片建档 → 抖音口播编剧与词画对齐 → AI 配音 → FFmpeg 快剪、BGM 闪避与关键词放大标黄字幕成片`。

---

## 一、3 分钟快速上手

### 1. 环境准备
* 安装 **Python 3.10+** 与 **FFmpeg**（确保终端运行 `ffmpeg -version` 和 `ffprobe -version` 正常）。
* 安装 Python 依赖（仅 3 个轻量包）：
  ```bash
  pip install -r requirements.txt
  ```

### 2. 配置 API Key（支持通义千问 / 豆包 / DeepSeek / OpenAI / Gemini）
复制 `.env.example` 为 `.env` 并填入 API Key：
```bash
# Windows CMD / PowerShell
copy .env.example .env
```
* 国内最推荐：**通义千问 DashScope**（`LLM_PROVIDER=openai_compatible`，填入 `OPENAI_API_KEY`，`VLM_MODEL=qwen-vl-max`，`LLM_MODEL=qwen-plus`）；
* 也原生支持 **Google Gemini**（设 `LLM_PROVIDER=gemini` 并填 `GEMINI_API_KEY`）。

### 3. 放入素材与资源
1. **原始手机视频**：放入 `input/` 目录（支持 `.mp4/.mov/.m4v/.mkv`；竖屏直接转标准 1080×1920，横屏自动高斯模糊背景铺底，自动去旋转和 VFR 漂移）。
2. **卖点配置**：复制 `mocks/brief.example.json` 为 `brief.json`，改成你的真实主题与卖点。
3. **字体与背景音乐（推荐）**：
   * 在 `assets/fonts/` 放入 1 个免费商用中文字体（如阿里巴巴普惠体 / 思源黑体，见 `assets/fonts/README.txt`），程序会自动识别字体名称；
   * 在 `assets/bgm/` 放入 1 首轻快无版权纯音乐（如 `default_bgm.mp3`），程序会自动挂载并开启人声闪避。

### 4. 一键生成抖音成片
```bash
python main.py --input input --brief brief.json --output output/final.mp4
```
运行完成后：
* 最终成片：`output/final.mp4`（1080×1920, 30fps, H.264 + AAC, -14 LUFS，可直接传手机抖音发布）
* AI 推荐标题与话题标签：`work/suggested_title.txt`

---

## 二、快速人工精修技巧（强烈推荐给样片提质）

如果你对自动跑出来的第一版成片大致满意，但想**微调 1~2 处细节**（例如把某句字幕换两个字、调整标黄关键词、或把开头镜头换一段更抓人的素材）：
1. 直接打开 `work/timeline.json` 修改对应字段（注意保留总时长与画面衔接，改完可跑一次 `python scripts/validate.py --timeline work/timeline.json --check-files`）；
2. **无需重跑大模型和配音**，仅重跑 Step 3 渲染（几秒钟出新片）：
   ```bash
   python main.py --start-step 3 --end-step 3 --timeline work/timeline.json --output output/final_v2.mp4
   ```

如需换不同配音音色或语速，直接修改 `.env` 中的 `TTS_VOICE`（如 `zh-CN-XiaoxiaoNeural` / `zh-CN-YunxiNeural`）和 `TTS_RATE`（如 `+8%`），再重跑 Step 2~3：
```bash
python main.py --start-step 2 --end-step 3 --brief brief.json --output output/final_v2.mp4
```

---

## 三、常用校验与单步调试命令

```bash
# 仅跑 Step 0（标准化手机素材）
python -m src.step0_normalize --input input --output work/normalized

# 仅跑 Step 1（多模态看片建档，默认自动跳过已缓存片段，加 --force 强制重跑）
python -m src.step1_index_clips --normalized-dir work/normalized --output work/clips_index.json

# 仅跑 Step 2（编剧选镜 + TTS 配音对齐）
python -m src.step2_plan_and_tts --clips work/clips_index.json --brief brief.json --output work/timeline.json

# 仅跑 Step 3（FFmpeg 渲染与 ASS 字幕烧录）
python -m src.step3_render_ffmpeg --timeline work/timeline.json --output output/final.mp4

# 校验 JSON 规范
python scripts/validate.py --clips work/clips_index.json --timeline work/timeline.json --check-files
```

---

## 四、目录说明

```text
douyin_auto_cut/
├── main.py                      # 全流程总入口（0 -> 1 -> 2 -> 3 + 自动校验）
├── requirements.txt             # 依赖清单（仅 3 个轻量包）
├── .env.example                 # 大模型与 TTS 环境变量模板
├── assets/
│   ├── fonts/                   # 免费商用字体目录（自动识别 .ttf/.otf 族名）
│   └── bgm/                     # 无版权背景音乐目录（自动挂载首首音频）
├── prompts/
│   ├── analyze_clip.txt         # 多模态看片建档 Prompt（可按需调优）
│   └── plan_montage.txt         # 抖音编剧与词画对齐 Prompt（可按需调优）
├── mocks/                       # 中性示例模板与校验用假数据
├── src/
│   ├── schema.py                # Pydantic 数据契约
│   ├── llm_client.py            # 多模态/文本大模型统一调用层（OpenAI 兼容 + Gemini）
│   ├── step0_normalize.py       # 手机素材标准化转码（CFR 30fps + 横屏模糊铺底）
│   ├── step1_index_clips.py     # 关键帧抽取 + 多模态建档
│   ├── step2_plan_and_tts.py    # 编剧选镜 + edge-tts 逐句配音与时间轴反推
│   ├── step3_subtitle_ass.py    # 抖音安全区 ASS 关键词标黄放大字幕生成
│   └── step3_render_ffmpeg.py   # FFmpeg 快剪、调色、BGM 闪避与字幕硬烧录
├── scripts/
│   └── validate.py              # JSON 规范自动校验器
├── input/                       # 放入原始手机视频
├── work/                        # 中间产物（normalized/、audio/、json）
└── output/                      # 最终成片 MP4
```
