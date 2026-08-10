#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP


DEFAULT_BASE_URL = "http://127.0.0.1:8088"
HERMES_ENV = Path.home() / ".hermes" / ".env"


def _load_env_file() -> None:
    if not HERMES_ENV.exists():
        return
    for raw_line in HERMES_ENV.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def _base_url() -> str:
    return os.getenv("NAS_AI_BASE_URL", DEFAULT_BASE_URL).rstrip("/")


def _env_value(name: str) -> str:
    value = os.getenv(name, "").strip()
    if value.startswith("${") and value.endswith("}"):
        value = ""
    return value


def _legacy_token() -> str:
    return _env_value("NAS_AI_API_TOKEN")


def _agent_token() -> str:
    return _env_value("NAS_AI_AGENT_API_KEY")


def _knowledge_base() -> str:
    return _env_value("NAS_AI_KNOWLEDGE_BASE")


def _scoped_route(action: str) -> tuple[str, str] | None:
    token = _agent_token()
    knowledge_base = _knowledge_base()
    if bool(token) != bool(knowledge_base):
        raise RuntimeError(
            "NAS_AI_AGENT_API_KEY and NAS_AI_KNOWLEDGE_BASE must be configured together"
        )
    if not token:
        return None
    slug = urllib.parse.quote(knowledge_base, safe="")
    return f"/api/v1/{slug}/{action}", token


def _request(
    method: str,
    path: str,
    payload: dict[str, Any] | None = None,
    *,
    token: str = "",
    allow_anonymous: bool = False,
    token_name: str = "NAS_AI_API_TOKEN",
) -> dict[str, Any]:
    if not token and not allow_anonymous:
        raise RuntimeError(f"{token_name} is not configured in ~/.hermes/.env")

    data = None
    headers = {"Accept": "application/json"}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"

    req = urllib.request.Request(
        f"{_base_url()}{path}",
        data=data,
        headers=headers,
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as response:
            body = response.read().decode("utf-8", errors="replace")
            return json.loads(body) if body else {}
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"NAS AI HTTP {exc.code}: {body}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"NAS AI connection failed: {exc}") from exc


def _format_results(data: dict[str, Any]) -> str:
    results = data.get("results") or []
    if not results:
        return json.dumps(data, ensure_ascii=False, indent=2)
    lines: list[str] = []
    for idx, item in enumerate(results, start=1):
        path = item.get("path", "")
        chunk_no = item.get("chunk_no", "")
        content = str(item.get("content", "")).strip()
        lines.append(f"[{idx}] {path}#{chunk_no}\n{content}")
    return "\n\n".join(lines)


def _format_wiki_results(data: dict[str, Any]) -> str:
    results = data.get("results") or []
    if not results:
        return json.dumps(data, ensure_ascii=False, indent=2)
    lines: list[str] = []
    for idx, item in enumerate(results, start=1):
        path = item.get("path", "")
        source_path = item.get("source_path") or item.get("page_type", "")
        content = str(item.get("content", "")).strip()
        lines.append(f"[{idx}] {path}\nsource: {source_path}\n{content}")
    return "\n\n".join(lines)


def _compact_query_response(data: dict[str, Any], max_context_chars: int) -> dict[str, Any]:
    compact = dict(data)
    compact_results = []
    fields = (
        "source_kind",
        "path",
        "source_path",
        "title",
        "page_type",
        "chunk_no",
        "score",
        "status",
        "locator",
    )
    for item in data.get("results") or []:
        compact_results.append(
            {key: item[key] for key in fields if key in item and item[key] is not None}
        )
    context = str(data.get("context") or "")
    truncated = len(context) > max_context_chars
    if truncated:
        context = f"{context[: max_context_chars - 1].rstrip()}…"
    compact["results"] = compact_results
    compact["context"] = context
    compact["response_mode"] = "compact"
    compact["context_truncated"] = bool(data.get("context_truncated")) or truncated
    return compact


def _scoped_compact_query(
    path: str,
    token: str,
    payload: dict[str, Any],
    max_context_chars: int,
) -> dict[str, Any]:
    compact_payload = payload | {
        "response_mode": "compact",
        "max_context_chars": max_context_chars,
    }
    try:
        data = _request(
            "POST",
            path,
            compact_payload,
            token=token,
            token_name="NAS_AI_AGENT_API_KEY",
        )
    except RuntimeError as exc:
        if "HTTP 422" not in str(exc):
            raise
        data = _request(
            "POST",
            path,
            payload,
            token=token,
            token_name="NAS_AI_AGENT_API_KEY",
        )
    return _compact_query_response(data, max_context_chars)


_load_env_file()
mcp = FastMCP(
    "nas_ai",
    instructions=(
        "Search and query the NAS AI Knowledge Index and compiled Wiki service. "
        "Use compiled Wiki tools first when the user asks about documents stored on the NAS."
    ),
)


@mcp.tool()
def nas_ai_health() -> str:
    """Check NAS AI service health and current index statistics."""
    scoped = _scoped_route("status")
    if scoped:
        path, token = scoped
        return json.dumps(
            _request("GET", path, token=token, token_name="NAS_AI_AGENT_API_KEY"),
            ensure_ascii=False,
            indent=2,
        )
    return json.dumps(
        _request("GET", "/health", token=_legacy_token(), allow_anonymous=True),
        ensure_ascii=False,
        indent=2,
    )


@mcp.tool()
def nas_ai_search(query: str, limit: int = 5) -> str:
    """Search indexed NAS documents and return source excerpts.

    Args:
        query: Keywords to search for.
        limit: Maximum number of results, between 1 and 30.
    """
    limit = max(1, min(int(limit or 5), 30))
    scoped = _scoped_route("search")
    if scoped:
        path, token = scoped
        data = _request(
            "POST",
            path,
            {"query": query, "limit": limit},
            token=token,
            token_name="NAS_AI_AGENT_API_KEY",
        )
    else:
        data = _request(
            "POST",
            "/search",
            {"query": query, "limit": limit},
            token=_legacy_token(),
        )
    return _format_results(data)


@mcp.tool()
def nas_ai_query(
    query: str,
    limit: int = 3,
    question: str | None = None,
    max_context_chars: int = 6000,
) -> str:
    """Return compiled Wiki context first, with raw NAS context as fallback.

    Args:
        query: Retrieval keywords.
        limit: Maximum number of source chunks, between 1 and 30.
        question: Optional user-facing question to pair with the retrieval query.
        max_context_chars: Maximum context characters returned to the Agent.
    """
    limit = max(1, min(int(limit or 3), 30))
    max_context_chars = max(500, min(int(max_context_chars or 6000), 30_000))
    payload: dict[str, Any] = {"query": query, "limit": limit}
    if question:
        payload["question"] = question
    scoped = _scoped_route("query")
    if scoped:
        path, token = scoped
        return json.dumps(
            _scoped_compact_query(path, token, payload, max_context_chars),
            ensure_ascii=False,
            indent=2,
        )
    try:
        wiki_data = _request(
            "POST",
            "/wiki/query",
            payload | {"status": "published"},
            token=_legacy_token(),
        )
        if wiki_data.get("results"):
            return json.dumps(
                _compact_query_response(wiki_data, max_context_chars),
                ensure_ascii=False,
                indent=2,
            )
    except RuntimeError:
        pass
    raw_data = _request("POST", "/query", payload, token=_legacy_token())
    raw_data["fallback"] = "compiled wiki returned no result or is unavailable; raw NAS chunks were used"
    return json.dumps(
        _compact_query_response(raw_data, max_context_chars),
        ensure_ascii=False,
        indent=2,
    )


@mcp.tool()
def nas_ai_wiki_search(query: str, limit: int = 5, status: str = "published") -> str:
    """Search compiled Wiki pages.

    Args:
        query: Keywords to search for.
        limit: Maximum number of results, between 1 and 30.
        status: published, staged, or any.
    """
    limit = max(1, min(int(limit or 5), 30))
    scoped = _scoped_route("search")
    if scoped:
        path, token = scoped
        data = _request(
            "POST",
            path,
            {"query": query, "limit": limit},
            token=token,
            token_name="NAS_AI_AGENT_API_KEY",
        )
    else:
        data = _request(
            "POST",
            "/wiki/search",
            {"query": query, "limit": limit, "status": status},
            token=_legacy_token(),
        )
    return _format_wiki_results(data)


@mcp.tool()
def nas_ai_wiki_query(
    query: str,
    limit: int = 3,
    question: str | None = None,
    status: str = "published",
    max_context_chars: int = 6000,
) -> str:
    """Return compiled Wiki context suitable for answering with source citations.

    Args:
        query: Retrieval keywords.
        limit: Maximum number of Wiki pages, between 1 and 30.
        question: Optional user-facing question to pair with the retrieval query.
        status: published, staged, or any.
        max_context_chars: Maximum context characters returned to the Agent.
    """
    limit = max(1, min(int(limit or 3), 30))
    max_context_chars = max(500, min(int(max_context_chars or 6000), 30_000))
    payload: dict[str, Any] = {"query": query, "limit": limit, "status": status}
    if question:
        payload["question"] = question
    scoped = _scoped_route("query")
    if scoped:
        path, token = scoped
        payload.pop("status", None)
        data = _scoped_compact_query(path, token, payload, max_context_chars)
    else:
        data = _request("POST", "/wiki/query", payload, token=_legacy_token())
        data = _compact_query_response(data, max_context_chars)
    return json.dumps(data, ensure_ascii=False, indent=2)


@mcp.tool()
def nas_ai_reindex(path_prefix: str, full: bool = True) -> str:
    """Reindex one NAS subdirectory.

    Args:
        path_prefix: NAS subdirectory relative to the WebDAV root. Required to
            avoid accidental full-root indexing.
        full: Whether to rebuild that subdirectory's index before scanning.
    """
    clean = (path_prefix or "").strip().strip("/")
    if not clean:
        raise ValueError("path_prefix is required; full NAS root indexing is intentionally blocked")
    params = urllib.parse.urlencode({"path_prefix": clean, "full": str(bool(full)).lower()})
    data = _request("POST", f"/admin/reindex?{params}", token=_legacy_token())
    return json.dumps(data, ensure_ascii=False, indent=2)


@mcp.tool()
def nas_ai_compile_wiki(path_prefix: str, publish: bool = False, max_files: int = 50, full: bool = False) -> str:
    """Compile one indexed NAS subdirectory into structured Wiki pages.

    Args:
        path_prefix: NAS subdirectory relative to the WebDAV root.
        publish: Whether to publish directly to the formal Wiki. False writes to staging first.
        max_files: Maximum source files to compile in this run, between 1 and 200.
        full: Whether to rebuild that subdirectory's raw index before compiling.
    """
    clean = (path_prefix or "").strip().strip("/")
    if not clean:
        raise ValueError("path_prefix is required; full NAS root compiling is intentionally blocked")
    max_files = max(1, min(int(max_files or 50), 200))
    params = urllib.parse.urlencode(
        {
            "path_prefix": clean,
            "full": str(bool(full)).lower(),
            "reindex_first": "true",
            "publish": str(bool(publish)).lower(),
            "max_files": max_files,
        }
    )
    data = _request("POST", f"/admin/compile?{params}", token=_legacy_token())
    return json.dumps(data, ensure_ascii=False, indent=2)


@mcp.tool()
def nas_ai_publish_wiki_run(run_id: str) -> str:
    """Publish a staged Wiki compile run into the formal Wiki."""
    clean = (run_id or "").strip()
    if not clean:
        raise ValueError("run_id is required")
    params = urllib.parse.urlencode({"run_id": clean})
    data = _request("POST", f"/admin/wiki/publish?{params}", token=_legacy_token())
    return json.dumps(data, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    try:
        mcp.run()
    except KeyboardInterrupt:
        sys.exit(0)
