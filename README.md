# douyin-auto-cut (Demo v0.1 完整可用版)

基于 Python + FFmpeg + 多模态大模型 + 整段连贯真人感语音合成的**自动化抖音竖屏短视频生成工具**。
往 `input/` 放入手机实拍视频素材、写好卖点配置与 API Key，**一条命令自动完成**：
`手机素材标准化转码 → AI 看片建档 → 抖音口语编剧与词画对齐 → MiniMax 整段一口气真人感配音 → FFmpeg 快剪、BGM 闪避与关键词放大标黄字幕成片`。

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
* **真人感配音（推荐 MiniMax T2A v2 整段合成）**：`TTS_PROVIDER=minimax`，填入 `MINIMAX_API_KEY`，默认使用 `speech-2.8-hd` 整段一口气合成 + 原生时间戳对齐（保留完整抑扬顿挫与呼吸感，也支持 10 秒声音克隆与 `edge_tts` 免费兜底）。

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

### 1. 切换 MiniMax 高表现力中文音色 / 语速 / 情绪
在 `.env` 中修改以下参数即可切换风格（无需改任何代码）：
* `MINIMAX_VOICE_ID`：
  * `Chinese (Mandarin)_Southern_Young_Man`（南方小哥 — 接地气商家烟火气，推荐！）
  * `Chinese (Mandarin)_Warm_Bestie`（温暖闺蜜 — 亲切自然探店女声，推荐！）
  * `Chinese (Mandarin)_Unrestrained_Young_Man`（不羁青年 — 高网感探店男声）
  * `Chinese (Mandarin)_Sincere_Adult`（真诚青年 — 热情明亮男声）
  * `Chinese (Mandarin)_Reliable_Executive`（沉稳高管 — 品质背书男声）
  * 或直接填入你的 **MiniMax 专属声音克隆 ID**
* `MINIMAX_SPEED`：建议 `1.05 ~ 1.12`
* `MINIMAX_EMOTION`：`happy`（轻快种草）/ `neutral`（自然）/ `calm`（沉稳）
* `TTS_PAUSE_SEC`：句间自然换气停顿，建议 `0.10 ~ 0.15`

改完后只需重跑 Step 2~3（复用已建档缓存，不重复扣看图费用）：
```bash
python main.py --start-step 2 --end-step 3 --brief brief.json --output output/final_v2.mp4
```

### 2. 秒级微调字幕或镜头
直接编辑 `work/timeline.json` 修改某句字幕、标黄词或开头镜头，然后只重跑 Step 3 渲染（几秒出新片）：
```bash
python main.py --start-step 3 --end-step 3 --timeline work/timeline.json --output output/final_v2.mp4
```
