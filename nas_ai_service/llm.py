from __future__ import annotations

import http.client
import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any

from .config import settings


@dataclass(frozen=True)
class LlmConfig:
    base_url: str
    api_key: str
    model: str
    api_mode: str
    timeout: int
    max_input_chars: int
    auth_mode: str = "api_key"


class LlmRequestError(RuntimeError):
    pass


def enabled(profile_id: int | None = None) -> bool:
    return _resolve_config(profile_id) is not None


def analyze_document(
    source_path: str,
    title: str,
    text: str,
    profile_id: int | None = None,
    *,
    raise_errors: bool = False,
) -> dict[str, Any] | None:
    config = _resolve_config(profile_id)
    if config is None:
        return None

    prompt = (
        "你是企业资料整理助手。请只基于给定文档内容输出 JSON，不要编造。"
        "字段固定为 summary, key_points, entities, actions, risks, tags, confidence。"
        "不确定的信息写入 risks 或把 confidence 降低。"
        "每个数组最多 8 项，每项尽量控制在 80 个中文字符以内。"
        "只输出一个 JSON object，不要输出 Markdown。"
    )
    content = text[: config.max_input_chars]
    user_content = (
        f"source_path: {source_path}\n"
        f"title: {title}\n\n"
        f"document:\n{content}"
    )
    mode = _api_mode(config.api_mode, config.base_url)
    if mode == "anthropic_messages":
        return _analyze_with_anthropic(
            config,
            prompt,
            user_content,
            raise_errors=raise_errors,
        )
    return _analyze_with_chat_completions(
        config,
        prompt,
        user_content,
        raise_errors=raise_errors,
    )


def test_profile(profile_id: int) -> dict[str, Any]:
    config = _resolve_config(profile_id)
    if config is None:
        return {"ok": False, "message": "模型配置未启用，或缺少接口地址、模型 ID、凭据。"}
    compatibility_error = _configuration_error(config)
    if compatibility_error:
        return {"ok": False, "message": compatibility_error}
    try:
        result = analyze_document(
            source_path="system/connection-test.txt",
            title="NAS AI connection test",
            text="这是一次连接测试。请把 summary 写为连接成功，不要补充其他事实。",
            profile_id=profile_id,
            raise_errors=True,
        )
    except LlmRequestError as exc:
        return {"ok": False, "message": str(exc)}
    if not result:
        return {"ok": False, "message": "模型已响应，但没有返回有效的 JSON 分析对象。"}
    return {"ok": True, "message": "模型连接成功。", "response_keys": sorted(result.keys())}


def _analyze_with_chat_completions(
    config: LlmConfig,
    prompt: str,
    user_content: str,
    *,
    raise_errors: bool = False,
) -> dict[str, Any] | None:
    endpoint = _chat_completions_endpoint(config.base_url)
    payload = {
        "model": config.model,
        "temperature": 0.1,
        "messages": [
            {"role": "system", "content": prompt},
            {"role": "user", "content": user_content},
        ],
    }
    response_data = _post_json(
        config,
        endpoint,
        payload,
        headers={},
        raise_errors=raise_errors,
    )
    if not response_data:
        return None
    try:
        message = response_data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        if raise_errors:
            raise LlmRequestError("模型接口返回成功，但响应中缺少文本内容。")
        return None
    result = _parse_json_object(message)
    if result is None and raise_errors:
        raise LlmRequestError("模型已响应，但没有返回有效的 JSON 分析对象。")
    return result


def _analyze_with_anthropic(
    config: LlmConfig,
    prompt: str,
    user_content: str,
    *,
    raise_errors: bool = False,
) -> dict[str, Any] | None:
    endpoint = _anthropic_messages_endpoint(config.base_url)
    payload = {
        "model": config.model,
        "max_tokens": 8192,
        "temperature": 0.1,
        "system": prompt,
        "messages": [{"role": "user", "content": user_content}],
    }
    response_data = _post_json(
        config,
        endpoint,
        payload,
        headers={"anthropic-version": "2023-06-01"},
        raise_errors=raise_errors,
    )
    if not response_data:
        return None
    message = _extract_anthropic_text(response_data)
    if not message:
        if raise_errors:
            raise LlmRequestError("模型接口返回成功，但响应中缺少文本内容。")
        return None
    result = _parse_json_object(message)
    if result is None and raise_errors:
        raise LlmRequestError("模型已响应，但没有返回有效的 JSON 分析对象。")
    return result


def _post_json(
    config: LlmConfig,
    endpoint: str,
    payload: dict[str, Any],
    headers: dict[str, str],
    *,
    raise_errors: bool = False,
) -> dict[str, Any] | None:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request_headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        **_auth_headers(config),
        **headers,
    }
    transient_error: BaseException | None = None
    for attempt in range(3):
        request = urllib.request.Request(
            endpoint,
            data=data,
            headers=request_headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=config.timeout) as response:
                body = response.read().decode("utf-8", errors="replace")
            try:
                return json.loads(body) if body else {}
            except json.JSONDecodeError as exc:
                if raise_errors:
                    raise LlmRequestError(
                        "模型接口返回的不是有效 JSON，请检查接口地址和协议。"
                    ) from exc
                return None
        except urllib.error.HTTPError as exc:
            message = _http_error_message(exc)
            if raise_errors:
                raise LlmRequestError(message) from exc
            return None
        except (
            urllib.error.URLError,
            TimeoutError,
            http.client.IncompleteRead,
            http.client.RemoteDisconnected,
            ConnectionError,
            OSError,
        ) as exc:
            transient_error = exc
            if attempt < 2:
                time.sleep(0.25 * (2**attempt))
                continue
            break
    if raise_errors and transient_error is not None:
        raise LlmRequestError(
            _connection_error_message(transient_error, config.timeout)
        ) from transient_error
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


def _auth_headers(config: LlmConfig) -> dict[str, str]:
    if config.auth_mode == "none" or not config.api_key:
        return {}
    if (
        _api_mode(config.api_mode, config.base_url) == "anthropic_messages"
        and config.auth_mode == "api_key"
    ):
        return {"x-api-key": config.api_key}
    return {"Authorization": f"Bearer {config.api_key}"}


def _configuration_error(config: LlmConfig) -> str | None:
    base_url = config.base_url.lower().rstrip("/")
    mode = _api_mode(config.api_mode, config.base_url)
    if "/anthropic" in base_url and mode != "anthropic_messages":
        return "接口地址是 Anthropic 兼容入口，请将接口类型改为 Anthropic Messages。"
    if base_url.endswith("/messages") and mode != "anthropic_messages":
        return "接口地址指向 Messages 协议，请将接口类型改为 Anthropic Messages。"
    if base_url.endswith("/chat/completions") and mode != "chat_completions":
        return "接口地址指向 Chat Completions，请将接口类型改为 OpenAI 兼容。"
    if "minimax" in base_url and not config.model.lower().startswith("minimax-"):
        return "MiniMax 模型 ID 需要填写完整名称，例如 MiniMax-M3，不能只填 M3。"
    return None


def _http_error_message(exc: urllib.error.HTTPError) -> str:
    if exc.code in {401, 403}:
        return f"模型接口鉴权失败（HTTP {exc.code}），请检查 API Key 和套餐权限。"
    if exc.code == 404:
        return "模型接口地址或协议不正确（HTTP 404）。"
    if exc.code == 429:
        return "模型接口触发限流或额度不足（HTTP 429），请稍后重试或检查套餐余额。"
    detail = ""
    try:
        body = exc.read().decode("utf-8", errors="replace")
        payload = json.loads(body)
        candidates = (
            payload.get("error", {}).get("message") if isinstance(payload.get("error"), dict) else None,
            payload.get("base_resp", {}).get("status_msg")
            if isinstance(payload.get("base_resp"), dict)
            else None,
            payload.get("message"),
        )
        detail = next((str(item).strip() for item in candidates if item), "")
    except (json.JSONDecodeError, OSError, AttributeError):
        detail = ""
    suffix = f"：{detail[:300]}" if detail else ""
    return f"模型接口返回 HTTP {exc.code}{suffix}"


def _connection_error_message(exc: BaseException, timeout: int) -> str:
    if isinstance(exc, TimeoutError):
        return f"模型接口在 {timeout} 秒内没有响应。"
    if isinstance(exc, urllib.error.URLError):
        detail = str(exc.reason)
    elif isinstance(exc, http.client.IncompleteRead):
        detail = "响应传输不完整"
    elif isinstance(exc, http.client.RemoteDisconnected):
        detail = "远端提前关闭连接"
    else:
        detail = str(exc)
    return f"模型连接暂时中断：{detail[:200]}。系统已重试 3 次。"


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


def _resolve_config(profile_id: int | None) -> LlmConfig | None:
    if profile_id is not None:
        from .management import get_llm_profile

        profile = get_llm_profile(profile_id, include_secret=True)
        if not profile["enabled"] or profile["api_mode"] == "disabled":
            return None
        api_key = str(profile.get("api_key") or "")
        auth_mode = str(profile.get("auth_mode") or "api_key")
        if not profile["base_url"] or not profile["model"]:
            return None
        if auth_mode != "none" and not api_key:
            return None
        return LlmConfig(
            base_url=profile["base_url"],
            api_key=api_key,
            model=profile["model"],
            api_mode=profile["api_mode"],
            auth_mode=auth_mode,
            timeout=int(profile["timeout_seconds"]),
            max_input_chars=int(profile["max_input_chars"]),
        )
    if not (settings.llm_base_url and settings.llm_model):
        return None
    if settings.llm_auth_mode != "none" and not settings.llm_api_key:
        return None
    return LlmConfig(
        base_url=settings.llm_base_url,
        api_key=settings.llm_api_key,
        model=settings.llm_model,
        api_mode=settings.llm_api_mode,
        auth_mode=settings.llm_auth_mode,
        timeout=settings.llm_timeout,
        max_input_chars=settings.compile_max_chars,
    )
