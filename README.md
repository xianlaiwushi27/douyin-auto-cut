# douyin-auto-cut (Demo v0.1 完整可用版)

基于 Python + FFmpeg + 多模态大模型 + 真人感语音合成的**自动化抖音竖屏短视频生成工具**。
往 `input/` 放入手机实拍视频素材、写好卖点配置与 API Key，**一条命令自动完成**：
`手机素材标准化转码 → AI 看片建档 → 抖音口播编剧与词画对齐 → 真人感 AI 配音 → FFmpeg 快剪、BGM 闪避与关键词放大标黄字幕成片`。

---

## 一、3 分钟快速上手

### 1. 环境准备
* 安装 **Python 3.10+** 与 **FFmpeg**（确保终端运行 `ffmpeg -version` 和 `ffprobe -version` 正常）。
* 安装 Python 依赖（仅 3 个轻量包）：
  ```bash
  pip install -r requirements.txt
  ```

### 2. 配置 API Key（推荐 DeepSeek + MiniMax 黄金组合）
复制 `.env.example` 为 `.env` 并填入你的 API Key：
```bash
# Windows CMD / PowerShell
copy .env.example .env
```
* **看图 + 写词（推荐 DeepSeek 官方 API）**：`OPENAI_BASE_URL=https://api.deepseek.com`，`VLM_MODEL=deepseek-flash`（原生支持多模态看图），`LLM_MODEL=deepseek-chat`（也兼容通义千问 / 豆包 / Gemini）；
* **真人感配音（推荐 MiniMax T2A v2）**：`TTS_PROVIDER=minimax`，填入 `MINIMAX_API_KEY`，默认使用 `speech-2.8-hd` + `female-tianmei`（支持多款抖音中文音色及声音克隆，也保留 `edge_tts` 免费兜底）。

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

## 二、快速换音色与人工精修技巧

### 1. 切换 MiniMax 真人音色 / 语速 / 情绪
在 `.env` 中修改以下参数即可切换风格（无需改任何代码）：
* `MINIMAX_VOICE_ID`：
  * `female-tianmei`（甜美种草女声，默认推荐）
  * `female-shaonv`（活泼清脆少女，适合轻快探店）
  * `female-yujie`（成熟大气女声）
  * `male-qn-qingse`（自然青年男声）
  * `male-qn-jingying`（沉稳质感男声，适合商家品质背书）
  * 或直接填入你的 **MiniMax 专属声音克隆 ID**
* `MINIMAX_SPEED`：建议 `1.05 ~ 1.12`
* `MINIMAX_EMOTION`：`happy`（轻快种草）/ `neutral`（自然）/ `calm`（沉稳）

改完后只需重跑 Step 2~3（复用已建档缓存，不重复扣看图费用）：
```bash
python main.py --start-step 2 --end-step 3 --brief brief.json --output output/final_v2.mp4
```

### 2. 秒级微调字幕或镜头
直接编辑 `work/timeline.json` 修改某句字幕、标黄词或开头镜头，然后只重跑 Step 3 渲染（几秒出新片）：
```bash
python main.py --start-step 3 --end-step 3 --timeline work/timeline.json --output output/final_v2.mp4
```

---

## 三、常用校验与单步调试命令

```bash
# 仅跑 Step 0（标准化手机素材）
python -m src.step0_normalize --input input --output work/normalized

# 仅跑 Step 1（多模态看片建档，默认自动跳过已缓存片段，加 --force 强制重跑）
python -m src.step1_index_clips --normalized-dir work/normalized --output work/clips_index.json

# 仅跑 Step 2（编剧选镜 + MiniMax/edge-tts 配音对齐）
python -m src.step2_plan_and_tts --clips work/clips_index.json --brief brief.json --output work/timeline.json

# 仅跑 Step 3（FFmpeg 渲染与 ASS 字幕烧录）
python -m src.step3_render_ffmpeg --timeline work/timeline.json --output output/final.mp4

# 校验 JSON 规范
python scripts/validate.py --clips work/clips_index.json --timeline work/timeline.json --check-files
```
