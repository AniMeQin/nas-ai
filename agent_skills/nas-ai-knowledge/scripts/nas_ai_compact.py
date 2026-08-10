#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any


def _request(
    base_url: str,
    method: str,
    path: str,
    *,
    token: str = "",
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    headers = {"Accept": "application/json"}
    data = None
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        f"{base_url.rstrip('/')}{path}",
        data=data,
        headers=headers,
        method=method,
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            body = response.read().decode("utf-8", errors="replace")
            return json.loads(body) if body else {}
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"NAS AI HTTP {exc.code}: {body}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"NAS AI connection failed: {exc}") from exc


def _require(value: str, name: str) -> str:
    clean = value.strip()
    if not clean:
        raise RuntimeError(f"{name} is required")
    return clean


def _scope_path(slug: str, operation: str) -> str:
    return f"/api/v1/{urllib.parse.quote(slug, safe='')}/{operation}"


def _compact(data: dict[str, Any], max_context_chars: int) -> dict[str, Any]:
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
    compact = dict(data)
    compact["results"] = [
        {key: item[key] for key in fields if key in item and item[key] is not None}
        for item in data.get("results") or []
    ]
    context = str(data.get("context") or "")
    truncated = len(context) > max_context_chars
    if truncated:
        context = f"{context[: max_context_chars - 1].rstrip()}…"
    compact["context"] = context
    compact["response_mode"] = "compact"
    compact["context_truncated"] = bool(data.get("context_truncated")) or truncated
    return compact


def _query(args: argparse.Namespace, token: str, slug: str) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "query": args.query,
        "limit": args.limit,
        "response_mode": "compact",
        "max_context_chars": args.max_context_chars,
    }
    if args.question:
        payload["question"] = args.question
    path = _scope_path(slug, "query")
    try:
        data = _request(args.base_url, "POST", path, token=token, payload=payload)
    except RuntimeError as exc:
        if "HTTP 422" not in str(exc):
            raise
        legacy_payload = {
            key: value
            for key, value in payload.items()
            if key not in {"response_mode", "max_context_chars"}
        }
        data = _request(args.base_url, "POST", path, token=token, payload=legacy_payload)
    return _compact(data, args.max_context_chars)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Use NAS AI scoped Agent API with compact, token-efficient output."
    )
    parser.add_argument(
        "--base-url",
        default=os.getenv("NAS_AI_BASE_URL", "http://127.0.0.1:8088"),
    )
    parser.add_argument("--api-key", default=os.getenv("NAS_AI_AGENT_API_KEY", ""))
    parser.add_argument(
        "--knowledge-base",
        default=os.getenv("NAS_AI_KNOWLEDGE_BASE", ""),
    )
    parser.add_argument("--pretty", action="store_true")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser(
        "health",
        help="Check public health or scoped status when credentials exist.",
    )
    commands.add_parser("list", help="List knowledge bases authorized for the Agent key.")
    commands.add_parser("status", help="Read status for the selected knowledge base.")

    search = commands.add_parser("search", help="Search exact phrases, paths, or identifiers.")
    search.add_argument("query")
    search.add_argument("--limit", type=int, default=5, choices=range(1, 31), metavar="1-30")

    query = commands.add_parser("query", help="Retrieve compact answer context.")
    query.add_argument("query")
    query.add_argument("--question")
    query.add_argument("--limit", type=int, default=3, choices=range(1, 31), metavar="1-30")
    query.add_argument("--max-context-chars", type=int, default=6000)
    return parser


def main() -> int:
    parser = _build_parser()
    args = parser.parse_args()
    try:
        token = args.api_key.strip()
        slug = args.knowledge_base.strip()
        if args.command == "health":
            if token and slug:
                result = _request(
                    args.base_url,
                    "GET",
                    _scope_path(slug, "status"),
                    token=token,
                )
            else:
                result = _request(args.base_url, "GET", "/health")
        elif args.command == "list":
            result = _request(
                args.base_url,
                "GET",
                "/api/v1/knowledge-bases",
                token=_require(token, "NAS_AI_AGENT_API_KEY"),
            )
        elif args.command == "status":
            result = _request(
                args.base_url,
                "GET",
                _scope_path(_require(slug, "NAS_AI_KNOWLEDGE_BASE"), "status"),
                token=_require(token, "NAS_AI_AGENT_API_KEY"),
            )
        elif args.command == "search":
            result = _request(
                args.base_url,
                "POST",
                _scope_path(_require(slug, "NAS_AI_KNOWLEDGE_BASE"), "search"),
                token=_require(token, "NAS_AI_AGENT_API_KEY"),
                payload={"query": args.query, "limit": args.limit},
            )
        else:
            result = _query(
                args,
                _require(token, "NAS_AI_AGENT_API_KEY"),
                _require(slug, "NAS_AI_KNOWLEDGE_BASE"),
            )
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    if args.pretty:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
