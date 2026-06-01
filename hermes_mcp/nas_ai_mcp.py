#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import ssl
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


def _token() -> str:
    token = os.getenv("NAS_AI_API_TOKEN", "").strip()
    if token.startswith("${") and token.endswith("}"):
        token = ""
    return token


def _ssl_context() -> ssl.SSLContext | None:
    verify = os.getenv("NAS_AI_SSL_NO_VERIFY", "").strip().lower()
    if verify in {"1", "true", "yes", "on"}:
        return ssl._create_unverified_context()
    return None


def _request(method: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    token = _token()
    if not token and path != "/health":
        raise RuntimeError("NAS_AI_API_TOKEN is not configured in ~/.hermes/.env")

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
        with urllib.request.urlopen(req, timeout=60, context=_ssl_context()) as response:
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
    return json.dumps(_request("GET", "/health"), ensure_ascii=False, indent=2)


@mcp.tool()
def nas_ai_search(query: str, limit: int = 5) -> str:
    """Search indexed NAS documents and return source excerpts.

    Args:
        query: Keywords to search for.
        limit: Maximum number of results, between 1 and 30.
    """
    limit = max(1, min(int(limit or 5), 30))
    data = _request("POST", "/search", {"query": query, "limit": limit})
    return _format_results(data)


@mcp.tool()
def nas_ai_query(query: str, limit: int = 5, question: str | None = None) -> str:
    """Return compiled Wiki context first, with raw NAS context as fallback.

    Args:
        query: Retrieval keywords.
        limit: Maximum number of source chunks, between 1 and 30.
        question: Optional user-facing question to pair with the retrieval query.
    """
    limit = max(1, min(int(limit or 5), 30))
    payload: dict[str, Any] = {"query": query, "limit": limit}
    if question:
        payload["question"] = question
    try:
        wiki_data = _request("POST", "/wiki/query", payload | {"status": "published"})
        if wiki_data.get("results"):
            return json.dumps(wiki_data, ensure_ascii=False, indent=2)
    except RuntimeError:
        pass
    raw_data = _request("POST", "/query", payload)
    raw_data["fallback"] = "compiled wiki returned no result or is unavailable; raw NAS chunks were used"
    return json.dumps(raw_data, ensure_ascii=False, indent=2)


@mcp.tool()
def nas_ai_wiki_search(query: str, limit: int = 5, status: str = "published") -> str:
    """Search compiled Wiki pages.

    Args:
        query: Keywords to search for.
        limit: Maximum number of results, between 1 and 30.
        status: published, staged, or any.
    """
    limit = max(1, min(int(limit or 5), 30))
    data = _request("POST", "/wiki/search", {"query": query, "limit": limit, "status": status})
    return _format_wiki_results(data)


@mcp.tool()
def nas_ai_wiki_query(query: str, limit: int = 5, question: str | None = None, status: str = "published") -> str:
    """Return compiled Wiki context suitable for answering with source citations.

    Args:
        query: Retrieval keywords.
        limit: Maximum number of Wiki pages, between 1 and 30.
        question: Optional user-facing question to pair with the retrieval query.
        status: published, staged, or any.
    """
    limit = max(1, min(int(limit or 5), 30))
    payload: dict[str, Any] = {"query": query, "limit": limit, "status": status}
    if question:
        payload["question"] = question
    data = _request("POST", "/wiki/query", payload)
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
    data = _request("POST", f"/admin/reindex?{params}")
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
    data = _request("POST", f"/admin/compile?{params}")
    return json.dumps(data, ensure_ascii=False, indent=2)


@mcp.tool()
def nas_ai_publish_wiki_run(run_id: str) -> str:
    """Publish a staged Wiki compile run into the formal Wiki."""
    clean = (run_id or "").strip()
    if not clean:
        raise ValueError("run_id is required")
    params = urllib.parse.urlencode({"run_id": clean})
    data = _request("POST", f"/admin/wiki/publish?{params}")
    return json.dumps(data, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    try:
        mcp.run()
    except KeyboardInterrupt:
        sys.exit(0)
