from __future__ import annotations

from typing import Any, Literal

from .indexer import connect, path_prefix_like, search
from .remote_sources import index_prefix, strip_index_prefix
from .wiki import search_wiki, wiki_graph


def knowledge_stats(kb: dict[str, Any]) -> dict[str, Any]:
    prefix = _scope_prefix(kb)
    like = path_prefix_like(prefix)
    with connect() as conn:
        row = conn.execute(
            """
            SELECT
              COUNT(*) AS files,
              SUM(CASE WHEN error IS NOT NULL THEN 1 ELSE 0 END) AS failures,
              MAX(indexed_at) AS last_indexed_at
            FROM files
            WHERE path = ? OR path LIKE ? ESCAPE '\\'
            """,
            (prefix, like),
        ).fetchone()
        chunks = conn.execute(
            """
            SELECT COUNT(*) AS chunks
            FROM chunks c
            JOIN files f ON f.id = c.file_id
            WHERE f.path = ? OR f.path LIKE ? ESCAPE '\\'
            """,
            (prefix, like),
        ).fetchone()["chunks"]
        pending_files = conn.execute(
            """
            SELECT COUNT(*) AS pending
            FROM files f
            LEFT JOIN wiki_pages p
              ON p.status = 'published'
             AND p.page_type = 'reference'
             AND p.source_path = f.path
             AND p.source_sha256 = f.sha256
            WHERE f.error IS NULL
              AND p.id IS NULL
              AND (f.path = ? OR f.path LIKE ? ESCAPE '\\')
            """,
            (prefix, like),
        ).fetchone()["pending"]
        wiki_rows = conn.execute(
            """
            SELECT status, COUNT(*) AS pages, MAX(compiled_at) AS last_compiled_at
            FROM wiki_pages
            WHERE page_type = 'reference'
              AND (source_path = ? OR source_path LIKE ? ESCAPE '\\')
            GROUP BY status
            """,
            (prefix, like),
        ).fetchall()
    pages = {item["status"]: item["pages"] for item in wiki_rows}
    compiled_values = [item["last_compiled_at"] for item in wiki_rows if item["last_compiled_at"]]
    return {
        "knowledge_base_id": kb["id"],
        "slug": kb["slug"],
        "path_prefix": kb["path_prefix"],
        "files": int(row["files"] or 0),
        "chunks": int(chunks or 0),
        "failures": int(row["failures"] or 0),
        "wiki_published": int(pages.get("published", 0)),
        "wiki_staged": int(pages.get("staged", 0)),
        "pending_files": int(pending_files or 0),
        "last_indexed_at": row["last_indexed_at"],
        "last_compiled_at": max(compiled_values) if compiled_values else None,
    }


def list_documents(
    kb: dict[str, Any],
    *,
    page: int = 1,
    page_size: int = 50,
    query: str | None = None,
    failures_only: bool = False,
) -> dict[str, Any]:
    prefix = _scope_prefix(kb)
    clean_page = max(1, page)
    clean_size = max(1, min(page_size, 100))
    where = ["(f.path = ? OR f.path LIKE ? ESCAPE '\\')"]
    params: list[Any] = [prefix, path_prefix_like(prefix)]
    clean_query = (query or "").strip()
    if clean_query:
        where.append("f.path LIKE ?")
        params.append(f"%{clean_query}%")
    if failures_only:
        where.append("f.error IS NOT NULL")
    where_sql = " AND ".join(where)
    with connect() as conn:
        total = conn.execute(
            f"SELECT COUNT(*) AS n FROM files f WHERE {where_sql}",
            params,
        ).fetchone()["n"]
        rows = conn.execute(
            f"""
            SELECT
              f.path, f.suffix, f.size, f.sha256, f.indexed_at, f.error,
              CASE WHEN p.id IS NULL THEN 0 ELSE 1 END AS wiki_published
            FROM files f
            LEFT JOIN wiki_pages p
              ON p.status = 'published'
             AND p.page_type = 'reference'
             AND p.source_path = f.path
             AND p.source_sha256 = f.sha256
            WHERE {where_sql}
            ORDER BY f.path
            LIMIT ? OFFSET ?
            """,
            (*params, clean_size, (clean_page - 1) * clean_size),
        ).fetchall()
    return {
        "page": clean_page,
        "page_size": clean_size,
        "total": int(total),
        "failures_only": failures_only,
        "items": [
            {
                "path": strip_index_prefix(kb, row["path"]),
                "suffix": row["suffix"],
                "size": row["size"],
                "sha256": row["sha256"],
                "indexed_at": row["indexed_at"],
                "error": row["error"],
                "wiki_published": bool(row["wiki_published"]),
            }
            for row in rows
        ],
    }


def list_document_failures(
    kb: dict[str, Any],
    *,
    limit: int = 20,
) -> dict[str, Any]:
    return list_documents(
        kb,
        page=1,
        page_size=max(1, min(limit, 100)),
        failures_only=True,
    )


def retrieve(kb: dict[str, Any], query: str, limit: int = 8) -> list[dict[str, Any]]:
    clean_limit = max(1, min(limit, 30))
    prefix = _scope_prefix(kb)
    mode = kb["retrieval_mode"]
    status = "published" if kb["published_only"] else "any"
    results: list[dict[str, Any]] = []
    if mode in {"wiki", "wiki_first"}:
        for item in search_wiki(query, clean_limit, status=status, path_prefix=prefix):
            results.append({"source_kind": "wiki", **_public_wiki_item(kb, item)})
    if mode in {"raw", "wiki_first"} and len(results) < clean_limit:
        remaining = clean_limit if mode == "raw" else clean_limit - len(results)
        for item in search(query, remaining, path_prefix=prefix):
            public_item = dict(item)
            public_item["path"] = strip_index_prefix(kb, item["path"])
            results.append({"source_kind": "raw", **public_item})
    return results[:clean_limit]


def query_context(
    kb: dict[str, Any],
    query: str,
    question: str | None = None,
    limit: int = 8,
    response_mode: Literal["full", "compact"] = "full",
    max_context_chars: int = 6000,
) -> dict[str, Any]:
    results = retrieve(kb, query, limit)
    blocks: list[str] = []
    citations: list[dict[str, Any]] = []
    compact_results: list[dict[str, Any]] = []
    context_length = 0
    context_truncated = False
    for item in results:
        if item["source_kind"] == "wiki":
            source = item.get("source_path") or item["path"]
            locator = f"wiki:{item['path']}"
            content = item["content"]
        else:
            source = item["path"]
            locator = f"source:{source}#{item['chunk_no']}"
            content = item["content"]
        block = f"[{locator}]\n{content}"
        if response_mode == "compact":
            separator_length = 2 if blocks else 0
            available = max_context_chars - context_length - separator_length
            if available <= 0:
                context_truncated = True
                break
            if len(block) > available:
                block = _truncate_text(block, available)
                context_truncated = True
            blocks.append(block)
            context_length += separator_length + len(block)
        else:
            blocks.append(block)
        citations.append(
            {
                "source_kind": item["source_kind"],
                "source_path": source,
                "locator": locator,
            }
        )
        compact_results.append(_compact_result(item, locator))
        if context_truncated:
            break
    return {
        "knowledge_base": {"slug": kb["slug"], "name": kb["name"]},
        "question": question or query,
        "query": query,
        "response_mode": response_mode,
        "results": results if response_mode == "full" else compact_results,
        "citations": citations,
        "context": "\n\n".join(blocks),
        "context_truncated": context_truncated,
        "instruction": "Only use the supplied context and cite the provided source paths.",
    }


def _compact_result(item: dict[str, Any], locator: str) -> dict[str, Any]:
    fields = (
        "source_kind",
        "path",
        "source_path",
        "title",
        "page_type",
        "chunk_no",
        "score",
        "status",
    )
    result = {key: item[key] for key in fields if key in item and item[key] is not None}
    result["locator"] = locator
    return result


def _truncate_text(value: str, limit: int) -> str:
    if len(value) <= limit:
        return value
    if limit <= 1:
        return value[:limit]
    return f"{value[: limit - 1].rstrip()}…"


def knowledge_graph(kb: dict[str, Any], max_pages: int = 80, max_topics: int = 60) -> dict[str, Any]:
    status = "published" if kb["published_only"] else "any"
    graph = wiki_graph(
        status=status,
        path_prefix=_scope_prefix(kb),
        max_pages=max_pages,
        max_topics=max_topics,
    )
    graph["path_prefix"] = kb["path_prefix"]
    for item in graph.get("nodes", []):
        if item.get("source_path"):
            item["source_path"] = strip_index_prefix(kb, item["source_path"])
        if item.get("path"):
            item["path"] = _public_wiki_path(kb, item["path"])
    return graph


def _scope_prefix(kb: dict[str, Any]) -> str:
    return index_prefix(kb, kb["path_prefix"])


def _public_wiki_item(kb: dict[str, Any], item: dict[str, Any]) -> dict[str, Any]:
    result = dict(item)
    result["source_path"] = strip_index_prefix(kb, result.get("source_path"))
    result["path"] = _public_wiki_path(kb, result["path"])
    return result


def _public_wiki_path(kb: dict[str, Any], value: str) -> str:
    namespace = str(kb.get("path_namespace") or "").strip().strip("/")
    if not namespace:
        return value
    return value.replace(f"/{namespace}/", "/", 1)
