"""
零额外 SDK 依赖的多模态 / 文本大模型统一调用层。

支持两种主流接入方式（在 .env 中通过 LLM_PROVIDER 切换）：
1. openai_compatible（默认）：兼容通义千问 DashScope、豆包火山方舟、DeepSeek、SiliconFlow、OpenAI 等
2. gemini：直接调用 Google Gemini REST API

仅依赖 Python 标准库 urllib + python-dotenv，避免复杂的 SDK 版本冲突。
"""

from __future__ import annotations

import base64
import json
import os
import re
import time
import urllib.error
import urllib.request
from typing import Any

from dotenv import load_dotenv

load_dotenv()


def _require_env(name: str) -> str:
    val = (os.getenv(name) or "").strip()
    if not val or val.startswith("your_"):
        raise RuntimeError(
            f"缺少有效的环境变量 {name}：请先复制 .env.example 为 .env 并填入真实 API Key。"
        )
    return val


def parse_json_response(raw_text: str) -> dict[str, Any]:
    """从大模型返回文本中稳健提取 JSON 对象（自动剥离 <think> 思考块与 Markdown 代码块）。"""
    text = re.sub(r"<think>[\s\S]*?</think>", "", raw_text, flags=re.IGNORECASE).strip()
    # 剥离 ```json ... ``` 包裹
    fence_match = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", text)
    if fence_match:
        text = fence_match.group(1).strip()

    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    # 兜底：截取最外层 { ... }
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end != -1 and end > start:
        try:
            parsed = json.loads(text[start : end + 1])
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError as exc:
            raise ValueError(f"模型返回内容无法解析为合法 JSON: {exc}\n原始输出:\n{raw_text[:600]}") from exc

    raise ValueError(f"模型返回内容中未找到 JSON 对象。\n原始输出:\n{raw_text[:600]}")


def _post_json(
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any],
    timeout: int = 120,
    max_retries: int = 2,
) -> dict[str, Any]:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    last_err: Exception | None = None

    for attempt in range(max_retries + 1):
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")
            last_err = RuntimeError(f"HTTP {exc.code} 调用失败 ({url}): {err_body[:500]}")
            if exc.code in {429, 500, 502, 503, 504} and attempt < max_retries:
                time.sleep(2.0 * (attempt + 1))
                continue
            raise last_err from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            last_err = RuntimeError(f"网络请求失败 ({url}): {exc}")
            if attempt < max_retries:
                time.sleep(2.0 * (attempt + 1))
                continue
            raise last_err from exc

    raise last_err or RuntimeError("未知网络请求错误")


def _call_openai_compatible(
    model: str,
    system_prompt: str,
    user_text: str,
    image_jpegs: list[bytes] | None = None,
    temperature: float = 0.4,
    api_key_env: str = "OPENAI_API_KEY",
    base_url_env: str = "OPENAI_BASE_URL",
) -> dict[str, Any]:
    raw_key = (os.getenv(api_key_env) or "").strip()
    api_key = raw_key if (raw_key and not raw_key.startswith("your_")) else _require_env("OPENAI_API_KEY")
    base_url = (
        (os.getenv(base_url_env) or "").strip()
        or (os.getenv("OPENAI_BASE_URL") or "https://api.deepseek.com").strip()
    ).rstrip("/")
    url = f"{base_url}/chat/completions"

    if image_jpegs:
        user_content: Any = [{"type": "text", "text": user_text}]
        for img_bytes in image_jpegs:
            b64 = base64.b64encode(img_bytes).decode("ascii")
            user_content.append(
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:image/jpeg;base64,{b64}"},
                }
            )
    else:
        user_content = user_text

    payload: dict[str, Any] = {
        "model": model,
        "temperature": temperature,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_content},
        ],
    }
    # 多数 OpenAI 兼容接口支持 json_object；部分视觉模型若不支持可在 .env 关闭
    if (os.getenv("DISABLE_JSON_MODE") or "").lower() != "true":
        payload["response_format"] = {"type": "json_object"}

    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key}",
    }
    resp = _post_json(url, headers, payload)
    try:
        content = resp["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise RuntimeError(f"OpenAI 兼容接口响应格式异常: {json.dumps(resp, ensure_ascii=False)[:500]}") from exc
    return parse_json_response(content)


def _call_gemini(
    model: str,
    system_prompt: str,
    user_text: str,
    image_jpegs: list[bytes] | None = None,
    temperature: float = 0.4,
) -> dict[str, Any]:
    api_key = _require_env("GEMINI_API_KEY")
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"

    parts: list[dict[str, Any]] = [{"text": user_text}]
    for img_bytes in image_jpegs or []:
        parts.append(
            {
                "inline_data": {
                    "mime_type": "image/jpeg",
                    "data": base64.b64encode(img_bytes).decode("ascii"),
                }
            }
        )

    payload: dict[str, Any] = {
        "system_instruction": {"parts": [{"text": system_prompt}]},
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": {
            "temperature": temperature,
            "responseMimeType": "application/json",
        },
    }
    headers = {"Content-Type": "application/json"}
    resp = _post_json(url, headers, payload)
    try:
        content = resp["candidates"][0]["content"]["parts"][0]["text"]
    except (KeyError, IndexError, TypeError) as exc:
        raise RuntimeError(f"Gemini 接口响应格式异常: {json.dumps(resp, ensure_ascii=False)[:500]}") from exc
    return parse_json_response(content)


def call_vlm_json(
    system_prompt: str,
    user_text: str,
    image_jpegs: list[bytes],
    temperature: float = 0.3,
) -> dict[str, Any]:
    """调用多模态视觉模型分析关键帧并返回 JSON 对象。"""
    provider = (os.getenv("LLM_PROVIDER") or "openai_compatible").strip().lower()
    if provider == "gemini":
        model = (os.getenv("GEMINI_VLM_MODEL") or "gemini-2.5-flash").strip()
        return _call_gemini(model, system_prompt, user_text, image_jpegs=image_jpegs, temperature=temperature)
    if provider == "openai_compatible":
        model = (os.getenv("VLM_MODEL") or "deepseek-flash").strip()
        return _call_openai_compatible(
            model,
            system_prompt,
            user_text,
            image_jpegs=image_jpegs,
            temperature=temperature,
            api_key_env="VLM_API_KEY",
            base_url_env="VLM_BASE_URL",
        )
    raise ValueError(f"不支持的 LLM_PROVIDER: {provider}（可选: openai_compatible | gemini）")


def call_llm_json(
    system_prompt: str,
    user_text: str,
    temperature: float = 0.6,
) -> dict[str, Any]:
    """调用文本大模型进行编剧选镜并返回 JSON 对象。"""
    provider = (os.getenv("LLM_PROVIDER") or "openai_compatible").strip().lower()
    if provider == "gemini":
        model = (os.getenv("GEMINI_LLM_MODEL") or "gemini-2.5-flash").strip()
        return _call_gemini(model, system_prompt, user_text, image_jpegs=None, temperature=temperature)
    if provider == "openai_compatible":
        model = (os.getenv("LLM_MODEL") or "deepseek-chat").strip()
        return _call_openai_compatible(model, system_prompt, user_text, image_jpegs=None, temperature=temperature)
    raise ValueError(f"不支持的 LLM_PROVIDER: {provider}（可选: openai_compatible | gemini）")
