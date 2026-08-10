from __future__ import annotations

import importlib.util
import json
import sys
import types
from pathlib import Path

import pytest


class _FakeFastMCP:
    def __init__(self, *_args, **_kwargs) -> None:
        pass

    def tool(self):
        return lambda function: function

    def run(self) -> None:
        return None


@pytest.fixture()
def hermes_module(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    fastmcp = types.ModuleType("mcp.server.fastmcp")
    fastmcp.FastMCP = _FakeFastMCP
    server = types.ModuleType("mcp.server")
    server.fastmcp = fastmcp
    mcp = types.ModuleType("mcp")
    mcp.server = server
    monkeypatch.setitem(sys.modules, "mcp", mcp)
    monkeypatch.setitem(sys.modules, "mcp.server", server)
    monkeypatch.setitem(sys.modules, "mcp.server.fastmcp", fastmcp)

    module_path = Path(__file__).parents[1] / "hermes_mcp" / "nas_ai_mcp.py"
    spec = importlib.util.spec_from_file_location("nas_ai_mcp_test", module_path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_hermes_prefers_scoped_agent_credentials(
    hermes_module,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NAS_AI_AGENT_API_KEY", "nasai_test_scoped")
    monkeypatch.setenv("NAS_AI_KNOWLEDGE_BASE", "team docs")
    monkeypatch.delenv("NAS_AI_API_TOKEN", raising=False)
    calls = []

    def fake_request(method, path, payload=None, **kwargs):
        calls.append((method, path, payload, kwargs))
        return {"results": []}

    monkeypatch.setattr(hermes_module, "_request", fake_request)
    hermes_module.nas_ai_search("alpha", 3)
    assert calls == [
        (
            "POST",
            "/api/v1/team%20docs/search",
            {"query": "alpha", "limit": 3},
            {"token": "nasai_test_scoped", "token_name": "NAS_AI_AGENT_API_KEY"},
        )
    ]


def test_hermes_rejects_partial_scope_configuration(
    hermes_module,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NAS_AI_AGENT_API_KEY", "nasai_test_scoped")
    monkeypatch.delenv("NAS_AI_KNOWLEDGE_BASE", raising=False)
    with pytest.raises(RuntimeError, match="must be configured together"):
        hermes_module.nas_ai_search("alpha")


def test_hermes_query_uses_compact_mode_and_falls_back_for_old_server(
    hermes_module,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NAS_AI_AGENT_API_KEY", "nasai_test_scoped")
    monkeypatch.setenv("NAS_AI_KNOWLEDGE_BASE", "team-a")
    calls = []

    def fake_request(method, path, payload=None, **kwargs):
        calls.append((method, path, payload, kwargs))
        if payload and payload.get("response_mode") == "compact":
            raise RuntimeError("NAS AI HTTP 422: unsupported field")
        return {
            "results": [
                {
                    "source_kind": "raw",
                    "path": "team-a/alpha.txt",
                    "chunk_no": 0,
                    "content": "alpha content",
                }
            ],
            "context": "[source:team-a/alpha.txt#0]\nalpha content",
        }

    monkeypatch.setattr(hermes_module, "_request", fake_request)
    result = json.loads(hermes_module.nas_ai_query("alpha"))
    assert calls[0][2] == {
        "query": "alpha",
        "limit": 3,
        "response_mode": "compact",
        "max_context_chars": 6000,
    }
    assert calls[1][2] == {"query": "alpha", "limit": 3}
    assert result["response_mode"] == "compact"
    assert result["context"] == "[source:team-a/alpha.txt#0]\nalpha content"
    assert "content" not in result["results"][0]
