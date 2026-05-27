from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any

from .config import settings


def enabled() -> bool:
    return bool(settings.llm_base_url and settings.llm_api_key and settings.llm_model)


def analyze_document(source_path: str, title: str, text: str) -> dict[str, Any] | None:
    if not enabled():
        return None

    prompt = (
        "你是企业资料整理助手。请只基于给定文档内容输出 JSON，不要编造。"
        "字段固定为 summary, key_points, entities, actions, risks, tags, confidence。"
        "不确定的信息写入 risks 或把 confidence 降低。"
        "每个数组最多 8 项，每项尽量控制在 80 个中文字符以内。"
        "只输出一个 JSON object，不要输出 Markdown。"
    )
    content = text[: settings.compile_max_chars]
    user_content = (
        f"source_path: {source_path}\n"
        f"title: {title}\n\n"
        f"document:\n{content}"
    )
    mode = _api_mode(settings.llm_api_mode, settings.llm_base_url)
    if mode == "anthropic_messages":
        return _analyze_with_anthropic(prompt, user_content)
    return _analyze_with_chat_completions(prompt, user_content)


def _analyze_with_chat_completions(prompt: str, user_content: str) -> dict[str, Any] | None:
    endpoint = _chat_completions_endpoint(settings.llm_base_url)
    payload = {
        "model": settings.llm_model,
        "temperature": 0.1,
        "messages": [
            {"role": "system", "content": prompt},
            {"role": "user", "content": user_content},
        ],
    }
    response_data = _post_json(endpoint, payload, headers={})
    if not response_data:
        return None
    try:
        message = response_data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        return None
    return _parse_json_object(message)


def _analyze_with_anthropic(prompt: str, user_content: str) -> dict[str, Any] | None:
    endpoint = _anthropic_messages_endpoint(settings.llm_base_url)
    payload = {
        "model": settings.llm_model,
        "max_tokens": 8192,
        "temperature": 0.1,
        "system": prompt,
        "messages": [{"role": "user", "content": user_content}],
    }
    response_data = _post_json(
        endpoint,
        payload,
        headers={"anthropic-version": "2023-06-01"},
    )
    if not response_data:
        return None
    message = _extract_anthropic_text(response_data)
    return _parse_json_object(message) if message else None


def _post_json(endpoint: str, payload: dict[str, Any], headers: dict[str, str]) -> dict[str, Any] | None:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request_headers = {
        "Authorization": f"Bearer {settings.llm_api_key}",
        "Content-Type": "application/json",
        "Accept": "application/json",
        **headers,
    }
    request = urllib.request.Request(endpoint, data=data, headers=request_headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=settings.llm_timeout) as response:
            body = response.read().decode("utf-8", errors="replace")
        return json.loads(body) if body else {}
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, json.JSONDecodeError):
        return None


def _chat_completions_endpoint(base_url: str) -> str:
    clean = base_url.rstrip("/")
    if clean.endswith("/chat/completions"):
        return clean
    if clean.endswith("/v1"):
        return f"{clean}/chat/completions"
    return f"{clean}/v1/chat/completions"


def _anthropic_messages_endpoint(base_url: str) -> str:
    clean = base_url.rstrip("/")
    if clean.endswith("/messages"):
        return clean
    if clean.endswith("/v1"):
        return f"{clean}/messages"
    return f"{clean}/v1/messages"


def _api_mode(configured_mode: str, base_url: str) -> str:
    mode = (configured_mode or "").strip().lower()
    if mode in {"anthropic", "anthropic_messages"}:
        return "anthropic_messages"
    if mode in {"chat_completions", "openai", "openai_compatible"}:
        return "chat_completions"
    if "/anthropic" in base_url.lower():
        return "anthropic_messages"
    return "chat_completions"


def _extract_anthropic_text(response_data: dict[str, Any]) -> str:
    content = response_data.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict) and isinstance(item.get("text"), str):
                parts.append(item["text"])
        return "\n".join(parts)
    try:
        return response_data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        return ""


def _parse_json_object(value: str) -> dict[str, Any] | None:
    text = value.strip()
    if text.startswith("```"):
        text = text.strip("`")
        if text.lower().startswith("json"):
            text = text[4:].strip()
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        pass

    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        try:
            parsed = json.loads(text[start : end + 1])
            return parsed if isinstance(parsed, dict) else None
        except json.JSONDecodeError:
            return None
    return None
