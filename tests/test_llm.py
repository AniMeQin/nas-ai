from __future__ import annotations

import http.client
import json

import pytest

from nas_ai_service import llm


class _FakeResponse:
    def __enter__(self):
        return self

    def __exit__(self, *_args) -> None:
        return None

    def read(self) -> bytes:
        return json.dumps(
            {
                "content": [
                    {"type": "thinking", "thinking": "internal reasoning"},
                    {"type": "text", "text": '{"summary":"ok"}'},
                ]
            }
        ).encode()


class _InvalidChatResponse(_FakeResponse):
    def read(self) -> bytes:
        return json.dumps(
            {"choices": [{"message": {"content": "连接成功，但没有按要求返回 JSON"}}]}
        ).encode()


def test_anthropic_request_uses_expected_auth_headers(monkeypatch) -> None:
    captured = {}

    def fake_urlopen(request, timeout):
        captured["headers"] = dict(request.header_items())
        captured["url"] = request.full_url
        captured["timeout"] = timeout
        return _FakeResponse()

    monkeypatch.setattr(llm.urllib.request, "urlopen", fake_urlopen)
    config = llm.LlmConfig(
        base_url="https://models.example.com/v1",
        api_key="test-provider-key",
        model="example-model",
        api_mode="anthropic_messages",
        timeout=7,
        max_input_chars=1000,
    )
    result = llm._analyze_with_anthropic(config, "system", "document")
    headers = {key.lower(): value for key, value in captured["headers"].items()}
    assert result == {"summary": "ok"}
    assert captured["url"] == "https://models.example.com/v1/messages"
    assert captured["timeout"] == 7
    assert headers["x-api-key"] == "test-provider-key"
    assert "authorization" not in headers
    assert headers["anthropic-version"] == "2023-06-01"


def test_no_auth_profile_does_not_send_credentials(monkeypatch) -> None:
    captured = {}

    def fake_urlopen(request, timeout):
        captured["headers"] = {key.lower(): value for key, value in request.header_items()}
        return _FakeResponse()

    monkeypatch.setattr(llm.urllib.request, "urlopen", fake_urlopen)
    config = llm.LlmConfig(
        base_url="http://127.0.0.1:11434/v1",
        api_key="",
        model="local-model",
        api_mode="anthropic_messages",
        auth_mode="none",
        timeout=7,
        max_input_chars=1000,
    )
    assert llm._analyze_with_anthropic(config, "system", "document") == {"summary": "ok"}
    assert "authorization" not in captured["headers"]
    assert "x-api-key" not in captured["headers"]


def test_profile_reports_anthropic_protocol_mismatch(monkeypatch) -> None:
    config = llm.LlmConfig(
        base_url="https://api.minimaxi.com/anthropic",
        api_key="test-provider-key",
        model="MiniMax-M3",
        api_mode="chat_completions",
        timeout=7,
        max_input_chars=1000,
    )
    monkeypatch.setattr(llm, "_resolve_config", lambda _profile_id: config)

    result = llm.test_profile(2)

    assert result["ok"] is False
    assert "Anthropic Messages" in result["message"]


def test_profile_reports_invalid_analysis_json(monkeypatch) -> None:
    config = llm.LlmConfig(
        base_url="https://models.example.com/v1",
        api_key="test-provider-key",
        model="example-model",
        api_mode="chat_completions",
        timeout=7,
        max_input_chars=1000,
    )
    monkeypatch.setattr(llm.urllib.request, "urlopen", lambda *_args, **_kwargs: _InvalidChatResponse())

    with pytest.raises(llm.LlmRequestError, match="有效的 JSON 分析对象"):
        llm._analyze_with_chat_completions(
            config,
            "system",
            "document",
            raise_errors=True,
        )


def test_transient_incomplete_response_is_retried(monkeypatch) -> None:
    attempts = 0

    def flaky_urlopen(*_args, **_kwargs):
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise http.client.IncompleteRead(b"partial", 100)
        return _FakeResponse()

    monkeypatch.setattr(llm.urllib.request, "urlopen", flaky_urlopen)
    monkeypatch.setattr(llm.time, "sleep", lambda _seconds: None)
    config = llm.LlmConfig(
        base_url="https://models.example.com/v1",
        api_key="test-provider-key",
        model="example-model",
        api_mode="anthropic_messages",
        timeout=7,
        max_input_chars=1000,
    )

    result = llm._analyze_with_anthropic(config, "system", "document")

    assert attempts == 3
    assert result == {"summary": "ok"}
