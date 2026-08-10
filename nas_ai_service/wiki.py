from __future__ import annotations

import hashlib
import json
import os
import posixpath
import re
import sqlite3
import shutil
import secrets
import threading
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import jieba

from . import llm
from .config import settings
from .indexer import connect, path_prefix_like
from .runtime_config import effective_source_limits, effective_source_root

try:
    import fcntl
except ImportError:  # pragma: no cover - production targets macOS/Linux.
    fcntl = None


_wiki_thread_lock = threading.RLock()


@dataclass
class IndexedDocument:
    path: str
    title: str
    suffix: str
    size: int
    sha256: str
    indexed_at: str
    content: str


@dataclass
class CompileStats:
    run_id: str
    path_prefix: str
    source_files: int = 0
    pages_staged: int = 0
    pages_published: int = 0
    llm_pages: int = 0
    heuristic_pages: int = 0
    staging_root: str = ""
    wiki_root: str = ""
    manifest_path: str = ""


def compile_wiki(
    path_prefix: str | None,
    max_files: int | None = None,
    publish: bool = False,
    pending_only: bool = False,
    llm_profile_id: int | None = None,
    refresh_synthetic: bool = False,
) -> CompileStats:
    with _exclusive_wiki_lock():
        return _compile_wiki_locked(
            path_prefix=path_prefix,
            max_files=max_files,
            publish=publish,
            pending_only=pending_only,
            llm_profile_id=llm_profile_id,
            refresh_synthetic=refresh_synthetic,
        )


def _compile_wiki_locked(
    path_prefix: str | None,
    max_files: int | None = None,
    publish: bool = False,
    pending_only: bool = False,
    llm_profile_id: int | None = None,
    refresh_synthetic: bool = False,
) -> CompileStats:
    clean_prefix = _normalize_prefix(path_prefix, allow_root=True)
    run_id = _new_run_id()
    max_file_count = max(1, min(max_files or settings.compile_max_files, 200))
    staging_root = settings.wiki_root / "_staging" / run_id
    staging_root.mkdir(parents=True, exist_ok=True)
    settings.wiki_root.mkdir(parents=True, exist_ok=True)
    _ensure_default_schema()

    docs = _load_indexed_documents(clean_prefix, max_file_count, pending_only=pending_only)
    stats = CompileStats(
        run_id=run_id,
        path_prefix=clean_prefix,
        source_files=len(docs),
        staging_root=str(staging_root),
        wiki_root=str(settings.wiki_root),
    )
    manifest: dict[str, Any] = {
        "run_id": run_id,
        "path_prefix": clean_prefix,
        "compiled_at": datetime.now(UTC).isoformat(),
        "publish_requested": publish,
        "entries": [],
        "delete_paths": [],
    }
    if not docs:
        if _indexed_document_count(clean_prefix) == 0:
            with connect() as conn:
                manifest["delete_paths"] = _published_paths_for_scope(
                    conn,
                    clean_prefix,
                )
            manifest_path = staging_root / ".manifest.json"
            manifest_path.write_text(
                json.dumps(manifest, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            stats.manifest_path = str(manifest_path)
            if publish and manifest["delete_paths"]:
                publish_stats = _publish_run_locked(run_id)
                stats.pages_published = publish_stats["pages_published"]
            return stats
        if not refresh_synthetic:
            manifest_path = staging_root / ".manifest.json"
            manifest_path.write_text(
                json.dumps(manifest, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            stats.manifest_path = str(manifest_path)
            return stats

    page_records: list[dict[str, Any]] = []

    with connect() as conn:
        for doc in docs:
            analysis, method = _analyze(doc, llm_profile_id)
            if method == "llm":
                stats.llm_pages += 1
            else:
                stats.heuristic_pages += 1
            page_path = _reference_page_path(doc)
            content = _render_reference_page(doc, analysis, method, run_id)
            _write_page(staging_root, page_path, content)
            _upsert_wiki_page(
                conn=conn,
                status="staged",
                run_id=run_id,
                page_path=page_path,
                title=doc.title,
                source_path=doc.path,
                source_sha256=doc.sha256,
                page_type="reference",
                content=content,
            )
            manifest_entry = {
                "path": page_path,
                "title": doc.title,
                "source_path": doc.path,
                "source_sha256": doc.sha256,
                "page_type": "reference",
                "analysis_method": method,
                "content_sha256": _content_sha256(content),
            }
            page_records.append({**manifest_entry, "content": content})
            manifest["entries"].append(manifest_entry)
            stats.pages_staged += 1

        manifest["delete_paths"].extend(
            _stale_published_reference_paths(conn, page_records)
        )
        scope_records = _scope_reference_page_records(
            conn,
            clean_prefix,
            page_records,
        )
        all_keywords = _scope_keywords(scope_records)
        synthetic_pages = _render_synthetic_pages(
            clean_prefix,
            run_id,
            scope_records,
            all_keywords,
        )
        for page_path, title, page_type, content in synthetic_pages:
            _write_page(staging_root, page_path, content)
            _upsert_wiki_page(
                conn=conn,
                status="staged",
                run_id=run_id,
                page_path=page_path,
                title=title,
                source_path=clean_prefix or None,
                source_sha256=None,
                page_type=page_type,
                content=content,
            )
            manifest["entries"].append(
                {
                    "path": page_path,
                    "title": title,
                    "source_path": clean_prefix or None,
                    "source_sha256": None,
                    "page_type": page_type,
                    "analysis_method": "synthetic",
                    "content_sha256": _content_sha256(content),
                }
            )
            stats.pages_staged += 1
        conn.commit()

    manifest["delete_paths"] = sorted(
        set(manifest["delete_paths"]) - {entry["path"] for entry in manifest["entries"]}
    )
    manifest_path = staging_root / ".manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    stats.manifest_path = str(manifest_path)

    if publish:
        publish_stats = _publish_run_locked(run_id)
        stats.pages_published = publish_stats["pages_published"]
    return stats


def compile_pending_wiki(
    path_prefix: str | None,
    max_files: int | None = None,
    publish: bool = True,
    llm_profile_id: int | None = None,
    refresh_synthetic: bool = False,
) -> CompileStats:
    return compile_wiki(
        path_prefix=path_prefix,
        max_files=max_files,
        publish=publish,
        pending_only=True,
        llm_profile_id=llm_profile_id,
        refresh_synthetic=refresh_synthetic,
    )


def publish_run(run_id: str) -> dict[str, Any]:
    with _exclusive_wiki_lock():
        return _publish_run_locked(run_id)


def _publish_run_locked(run_id: str) -> dict[str, Any]:
    clean_run_id = _clean_run_id(run_id)
    staging_root = settings.wiki_root / "_staging" / clean_run_id
    if not staging_root.exists():
        raise ValueError(f"staging run not found: {clean_run_id}")
    manifest = _load_publish_manifest(staging_root, clean_run_id)
    entries = manifest["entries"]
    delete_paths = set(manifest["delete_paths"])
    entry_paths = {entry["path"] for entry in entries}
    delete_paths.difference_update(entry_paths)
    backup_root = staging_root / ".publish-backup"
    backup_root.mkdir(parents=True, exist_ok=True)
    journal_path = staging_root / ".publish-journal.json"
    touched_targets: list[tuple[Path, Path | None]] = []
    prepared_files: list[tuple[Path, Path]] = []
    pages_published = 0
    database_committed = False
    conn = connect()
    try:
        scope = str(manifest.get("path_prefix") or "")
        publish_records: list[dict[str, Any]] = []
        for entry in entries:
            title = str(entry.get("title") or "").strip()
            page_type = str(entry.get("page_type") or "").strip()
            source_path_value = entry.get("source_path")
            source_path = (
                str(source_path_value).strip()
                if source_path_value is not None
                else None
            )
            source_sha256_value = entry.get("source_sha256")
            source_sha256 = (
                str(source_sha256_value).strip()
                if source_sha256_value is not None
                else None
            )
            if not title or not page_type:
                raise ValueError("staging manifest page metadata is invalid")
            _validate_manifest_scope(scope, source_path, page_type)
            staged_path = staging_root / _safe_wiki_rel_path(entry["path"])
            if not staged_path.is_file():
                raise ValueError(f"staged page is missing: {entry['path']}")
            content = staged_path.read_text(encoding="utf-8")
            content_hash = _content_sha256(content)
            if content_hash != entry["content_sha256"]:
                raise ValueError(f"staged page checksum mismatch: {entry['path']}")
            target = settings.wiki_root / _safe_wiki_rel_path(entry["path"])
            target.parent.mkdir(parents=True, exist_ok=True)
            temporary = target.with_name(f".{target.name}.{clean_run_id}.tmp")
            shutil.copy2(staged_path, temporary)
            prepared_files.append((temporary, target))
            publish_records.append(
                {
                    "path": entry["path"],
                    "title": title,
                    "source_path": source_path,
                    "source_sha256": source_sha256,
                    "page_type": page_type,
                    "content": content,
                }
            )

        action_paths = sorted(delete_paths | entry_paths)
        for page_path in action_paths:
            target = settings.wiki_root / _safe_wiki_rel_path(page_path)
            backup = _backup_publish_target(target, backup_root, page_path)
            touched_targets.append((target, backup))
        _write_json_atomic(
            journal_path,
            {
                "version": 1,
                "run_id": clean_run_id,
                "state": "prepared",
                "targets": [
                    {
                        "path": target.relative_to(settings.wiki_root).as_posix(),
                        "has_backup": backup is not None,
                    }
                    for target, backup in touched_targets
                ],
            },
        )
        conn.execute("BEGIN IMMEDIATE")
        for page_path in sorted(delete_paths):
            target = settings.wiki_root / _safe_wiki_rel_path(page_path)
            target.unlink(missing_ok=True)
            _delete_wiki_page(conn, "published", page_path)
        for temporary, target in prepared_files:
            os.replace(temporary, target)
        for row in publish_records:
            _upsert_wiki_page(
                conn=conn,
                status="published",
                run_id=clean_run_id,
                page_path=row["path"],
                title=row["title"],
                source_path=row["source_path"],
                source_sha256=row["source_sha256"],
                page_type=row["page_type"],
                content=row["content"],
            )
            pages_published += 1
        conn.commit()
        database_committed = True
        try:
            _write_json_atomic(
                journal_path,
                {
                    "version": 1,
                    "run_id": clean_run_id,
                    "state": "committed",
                    "targets": [
                        {
                            "path": target.relative_to(settings.wiki_root).as_posix(),
                            "has_backup": backup is not None,
                        }
                        for target, backup in touched_targets
                    ],
                },
            )
        except OSError:
            pass
    except BaseException:
        conn.rollback()
        if not database_committed:
            for target, backup in reversed(touched_targets):
                if backup is None:
                    target.unlink(missing_ok=True)
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(backup, target)
        raise
    finally:
        conn.close()
        for temporary, _target in prepared_files:
            temporary.unlink(missing_ok=True)
        journal_path.unlink(missing_ok=True)
        shutil.rmtree(backup_root, ignore_errors=True)
    return {
        "ok": True,
        "run_id": clean_run_id,
        "pages_published": pages_published,
        "wiki_root": str(settings.wiki_root),
    }


def recover_incomplete_publications() -> list[dict[str, Any]]:
    recovered: list[dict[str, Any]] = []
    staging_parent = settings.wiki_root / "_staging"
    if not staging_parent.exists():
        return recovered
    with _exclusive_wiki_lock():
        for journal_path in sorted(staging_parent.glob("*/.publish-journal.json")):
            run_id = journal_path.parent.name
            try:
                result = _recover_publish_journal(journal_path, run_id)
            except Exception as exc:  # noqa: BLE001 - preserve evidence on unsafe recovery.
                recovered.append(
                    {"run_id": run_id, "status": "error", "error": str(exc)}
                )
            else:
                recovered.append(result)
    return recovered


def search_wiki(
    query: str,
    limit: int = 10,
    status: str = "published",
    path_prefix: str | None = None,
) -> list[dict[str, Any]]:
    clean_status = _normalize_status(status)
    clean_scope = _normalize_prefix(path_prefix, allow_root=True)
    scope_plain = ""
    scope_aliased = ""
    scope_params: tuple[str, ...] = ()
    if clean_scope:
        scope_plain = " AND (source_path = ? OR source_path LIKE ? ESCAPE '\\')"
        scope_aliased = " AND (p.source_path = ? OR p.source_path LIKE ? ESCAPE '\\')"
        scope_params = (clean_scope, path_prefix_like(clean_scope))
    tokens = _match_query(query)
    clean_query = query.strip().strip("/")
    like = f"%{query}%"
    title_like = like
    path_like = f"%{clean_query}%" if clean_query else like
    prefix_like = f"{clean_query}/%" if clean_query else ""
    looks_like_path = "/" in query or "\\" in query
    rows = []
    with connect() as conn:
        if looks_like_path and clean_query:
            rows = conn.execute(
                f"""
                SELECT
                    path,
                    title,
                    source_path,
                    page_type,
                    status,
                    content,
                    CASE
                        WHEN source_path = ? OR path = ? THEN 0
                        WHEN source_path LIKE ? OR path LIKE ? THEN 1
                        ELSE 2
                    END AS score
                FROM wiki_pages
                WHERE (? = 'any' OR status = ?)
                  {scope_plain}
                  AND (
                    source_path = ?
                    OR path = ?
                    OR COALESCE(source_path, '') LIKE ?
                    OR path LIKE ?
                  )
                ORDER BY CASE WHEN page_type = 'reference' THEN 0 ELSE 1 END, score, compiled_at DESC
                LIMIT ?
                """,
                (
                    clean_query,
                    clean_query,
                    prefix_like,
                    prefix_like,
                    clean_status,
                    clean_status,
                    *scope_params,
                    clean_query,
                    clean_query,
                    prefix_like,
                    prefix_like,
                    limit,
                ),
            ).fetchall()
            if not rows:
                return []
        if not rows and tokens:
            try:
                rows = conn.execute(
                    f"""
                    SELECT p.path, p.title, p.source_path, p.page_type, p.status, p.content, bm25(wiki_pages_fts) AS score
                    FROM wiki_pages_fts
                    JOIN wiki_pages p ON p.id = wiki_pages_fts.page_id
                    WHERE wiki_pages_fts MATCH ? AND (? = 'any' OR p.status = ?)
                      {scope_aliased}
                    ORDER BY CASE WHEN p.page_type = 'reference' THEN 0 ELSE 1 END, score
                    LIMIT ?
                    """,
                    (tokens, clean_status, clean_status, *scope_params, limit),
                ).fetchall()
            except sqlite3.OperationalError:
                rows = []
        if not rows:
            rows = conn.execute(
                f"""
                SELECT
                    path,
                    title,
                    source_path,
                    page_type,
                    status,
                    content,
                    CASE
                        WHEN source_path = ? OR path = ? THEN 0
                        WHEN ? <> '' AND (source_path LIKE ? OR path LIKE ?) THEN 1
                        WHEN title LIKE ? THEN 2
                        WHEN source_path LIKE ? OR path LIKE ? THEN 3
                        ELSE 4
                    END AS score
                FROM wiki_pages
                WHERE (? = 'any' OR status = ?)
                  {scope_plain}
                  AND (
                    content LIKE ?
                    OR title LIKE ?
                    OR path LIKE ?
                    OR COALESCE(source_path, '') LIKE ?
                  )
                ORDER BY CASE WHEN page_type = 'reference' THEN 0 ELSE 1 END, score, compiled_at DESC
                LIMIT ?
                """,
                (
                    clean_query,
                    clean_query,
                    prefix_like,
                    prefix_like,
                    prefix_like,
                    title_like,
                    path_like,
                    path_like,
                    clean_status,
                    clean_status,
                    *scope_params,
                    like,
                    title_like,
                    path_like,
                    path_like,
                    limit,
                ),
            ).fetchall()
    return [
        {
            "path": row["path"],
            "title": row["title"],
            "source_path": row["source_path"],
            "page_type": row["page_type"],
            "status": row["status"],
            "score": row["score"],
            "content": _excerpt(row["content"], query),
        }
        for row in rows
    ]


def wiki_summary() -> dict[str, Any]:
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT status, COUNT(*) AS pages
            FROM wiki_pages
            GROUP BY status
            """
        ).fetchall()
        latest = conn.execute(
            """
            SELECT run_id, MAX(compiled_at) AS compiled_at, COUNT(*) AS pages
            FROM wiki_pages
            WHERE run_id IS NOT NULL
            GROUP BY run_id
            ORDER BY compiled_at DESC
            LIMIT 10
            """
        ).fetchall()
    return {
        "wiki_root": str(settings.wiki_root),
        "schema_root": str(settings.schema_root),
        "pages_by_status": {row["status"]: row["pages"] for row in rows},
        "recent_runs": [dict(row) for row in latest],
    }


def coverage_summary() -> dict[str, Any]:
    roots = _source_roots()
    indexed_counts: Counter[str] = Counter()
    published_counts: Counter[str] = Counter()
    pending_counts: Counter[str] = Counter()
    with connect() as conn:
        for row in conn.execute("SELECT path FROM files WHERE error IS NULL").fetchall():
            indexed_counts[_top_level(row["path"])] += 1
        for row in conn.execute(
            "SELECT source_path FROM wiki_pages WHERE status = 'published' AND source_path IS NOT NULL"
        ).fetchall():
            published_counts[_top_level(row["source_path"])] += 1
        pending_rows = conn.execute(
            """
            SELECT f.path
            FROM files f
            LEFT JOIN wiki_pages p
              ON p.status = 'published'
             AND p.page_type = 'reference'
             AND p.source_path = f.path
             AND p.source_sha256 = f.sha256
            WHERE f.error IS NULL AND p.id IS NULL
            """
        ).fetchall()
        for row in pending_rows:
            pending_counts[_top_level(row["path"])] += 1

    all_roots = sorted(set(roots) | set(indexed_counts) | set(published_counts) | set(pending_counts))
    return {
        "source_root": str(effective_source_root()),
        "roots": [
            {
                "path_prefix": root,
                "indexed_files": indexed_counts[root],
                "published_pages": published_counts[root],
                "pending_files": pending_counts[root],
            }
            for root in all_roots
        ],
    }


def wiki_graph(
    status: str = "published",
    path_prefix: str | None = None,
    max_pages: int = 80,
    max_topics: int = 60,
) -> dict[str, Any]:
    clean_status = _normalize_status(status)
    clean_prefix = (path_prefix or "").strip().strip("/")
    max_page_count = max(1, min(max_pages, 200))
    max_topic_count = max(1, min(max_topics, 120))
    where = ["page_type = 'reference'"]
    params: list[Any] = []
    if clean_status != "any":
        where.append("status = ?")
        params.append(clean_status)
    if clean_prefix:
        if ".." in Path(clean_prefix).parts:
            raise ValueError("invalid path_prefix")
        where.append("(source_path = ? OR source_path LIKE ? ESCAPE '\\')")
        params.extend([clean_prefix, path_prefix_like(clean_prefix)])

    with connect() as conn:
        rows = conn.execute(
            f"""
            SELECT path, title, source_path, page_type, status, content, compiled_at
            FROM wiki_pages
            WHERE {' AND '.join(where)}
            ORDER BY compiled_at DESC, title
            LIMIT ?
            """,
            (*params, max_page_count),
        ).fetchall()

    pages: list[dict[str, Any]] = []
    topic_counts: Counter[str] = Counter()
    page_topics: dict[str, list[str]] = {}
    for row in rows:
        page_id = f"page:{row['path']}"
        topics = _extract_page_topics(row["content"], limit=12)
        if not topics:
            topics = _top_keywords(row["content"], 8)
        topics = [_clean_topic(topic) for topic in topics if _clean_topic(topic)]
        deduped_topics = list(dict.fromkeys(topics))[:12]
        topic_counts.update(deduped_topics)
        page_topics[page_id] = deduped_topics
        pages.append(
            {
                "id": page_id,
                "label": row["title"],
                "type": "page",
                "path": row["path"],
                "source_path": row["source_path"],
                "status": row["status"],
                "compiled_at": row["compiled_at"],
            }
        )

    repeated_topics = [topic for topic, count in topic_counts.most_common() if count >= 2]
    single_topics = [topic for topic, count in topic_counts.most_common() if count == 1]
    selected_topics = set((repeated_topics + single_topics)[:max_topic_count])

    nodes: list[dict[str, Any]] = pages[:]
    topic_id_by_label = {
        topic: f"topic:{_graph_id(topic)}"
        for topic in selected_topics
    }
    for topic in selected_topics:
        nodes.append(
            {
                "id": topic_id_by_label[topic],
                "label": topic,
                "type": "topic",
                "count": topic_counts[topic],
            }
        )

    edges: list[dict[str, Any]] = []
    edge_keys: set[tuple[str, str, str]] = set()
    for page in pages:
        for topic in page_topics.get(page["id"], []):
            if topic not in selected_topics:
                continue
            target = topic_id_by_label[topic]
            key = (page["id"], target, "mentions")
            if key in edge_keys:
                continue
            edge_keys.add(key)
            edges.append(
                {
                    "source": page["id"],
                    "target": target,
                    "type": "mentions",
                    "label": topic,
                    "weight": 1,
                }
            )

    pair_edges: list[dict[str, Any]] = []
    for idx, left in enumerate(pages):
        left_topics = set(page_topics.get(left["id"], [])) & selected_topics
        for right in pages[idx + 1 :]:
            shared = sorted(left_topics & set(page_topics.get(right["id"], [])))
            if len(shared) < 2:
                continue
            pair_edges.append(
                {
                    "source": left["id"],
                    "target": right["id"],
                    "type": "related",
                    "label": " / ".join(shared[:4]),
                    "weight": len(shared),
                    "shared_topics": shared,
                }
            )
    pair_edges.sort(key=lambda item: item["weight"], reverse=True)
    edges.extend(pair_edges[:120])

    return {
        "status": clean_status,
        "path_prefix": clean_prefix,
        "nodes": nodes,
        "edges": edges,
        "stats": {
            "pages": len(pages),
            "topics": len(selected_topics),
            "edges": len(edges),
            "related_edges": len(pair_edges[:120]),
        },
    }


def _load_indexed_documents(path_prefix: str, max_files: int, pending_only: bool = False) -> list[IndexedDocument]:
    where = ["f.error IS NULL"]
    params: list[Any] = []
    if path_prefix:
        where.append("(f.path = ? OR f.path LIKE ? ESCAPE '\\')")
        params.extend([path_prefix, path_prefix_like(path_prefix)])
    if pending_only:
        where.append("p.id IS NULL")
    with connect() as conn:
        files = conn.execute(
            f"""
            SELECT f.path, f.suffix, f.size, f.sha256, f.indexed_at
            FROM files f
            LEFT JOIN wiki_pages p
              ON p.status = 'published'
             AND p.page_type = 'reference'
             AND p.source_path = f.path
             AND p.source_sha256 = f.sha256
            WHERE {' AND '.join(where)}
            ORDER BY f.indexed_at DESC, f.path
            LIMIT ?
            """,
            (*params, max_files),
        ).fetchall()
        docs: list[IndexedDocument] = []
        for file_row in files:
            chunks = conn.execute(
                """
                SELECT c.content
                FROM chunks c
                JOIN files f ON f.id = c.file_id
                WHERE f.path = ?
                ORDER BY c.chunk_no
                """,
                (file_row["path"],),
            ).fetchall()
            content = "\n\n".join(row["content"] for row in chunks)
            docs.append(
                IndexedDocument(
                    path=file_row["path"],
                    title=Path(file_row["path"]).stem,
                    suffix=file_row["suffix"],
                    size=file_row["size"],
                    sha256=file_row["sha256"],
                    indexed_at=file_row["indexed_at"],
                    content=content[: settings.compile_max_chars],
                )
            )
    return docs


def _analyze(doc: IndexedDocument, llm_profile_id: int | None = None) -> tuple[dict[str, Any], str]:
    llm_result = llm.analyze_document(doc.path, doc.title, doc.content, profile_id=llm_profile_id)
    if llm_result:
        return _normalize_analysis(llm_result, doc), "llm"
    return _heuristic_analysis(doc), "heuristic"


def _normalize_analysis(value: dict[str, Any], doc: IndexedDocument) -> dict[str, Any]:
    fallback = _heuristic_analysis(doc)
    normalized = fallback | value
    for key in ("key_points", "entities", "actions", "risks", "tags"):
        normalized[key] = _as_list(normalized.get(key))
    normalized["summary"] = str(normalized.get("summary") or fallback["summary"]).strip()
    normalized["confidence"] = normalized.get("confidence", "medium")
    return normalized


def _heuristic_analysis(doc: IndexedDocument) -> dict[str, Any]:
    lines = [line.strip() for line in doc.content.splitlines() if line.strip()]
    sentences = _split_sentences(" ".join(lines))
    headings = [line.lstrip("#").strip() for line in lines if line.startswith("#")][:8]
    keywords = _top_keywords(doc.content, 12)
    key_points = headings[:4] + sentences[: max(0, 6 - len(headings[:4]))]
    actions = _lines_matching(lines, ("需要", "应", "必须", "负责", "提交", "审批", "确认", "完成"), 6)
    risks = _lines_matching(lines, ("风险", "问题", "异常", "失败", "禁止", "不允许", "注意", "缺少"), 6)
    summary = "；".join(sentences[:3])[:480] or f"{doc.title} 的资料页，来源于 NAS 文档。"
    return {
        "summary": summary,
        "key_points": key_points[:8],
        "entities": keywords[:10],
        "actions": actions,
        "risks": risks,
        "tags": keywords[:8],
        "confidence": "medium",
    }


def _render_reference_page(doc: IndexedDocument, analysis: dict[str, Any], method: str, run_id: str) -> str:
    source_excerpt = doc.content[:1800].strip()
    source_fence = _markdown_fence(source_excerpt)
    return "\n".join(
        [
            f"# {doc.title}",
            "",
            "## Source",
            f"- Source path: `{doc.path}`",
            f"- Source sha256: `{doc.sha256}`",
            f"- Indexed at: `{doc.indexed_at}`",
            f"- Compile run: `{run_id}`",
            f"- Analysis method: `{method}`",
            f"- Confidence: `{analysis.get('confidence', 'medium')}`",
            "",
            "## Summary",
            str(analysis.get("summary", "")).strip() or "No summary generated.",
            "",
            "## Key Points",
            _markdown_list(_as_list(analysis.get("key_points")), "No key points extracted."),
            "",
            "## Entities And Tags",
            _markdown_list(_as_list(analysis.get("entities")) + _as_list(analysis.get("tags")), "No tags extracted."),
            "",
            "## Actions",
            _markdown_list(_as_list(analysis.get("actions")), "No explicit actions extracted."),
            "",
            "## Risks Or Open Questions",
            _markdown_list(_as_list(analysis.get("risks")), "No explicit risks extracted."),
            "",
            "## Source Excerpt",
            f"{source_fence}text",
            source_excerpt,
            source_fence,
            "",
        ]
    )


def _render_synthetic_pages(
    path_prefix: str,
    run_id: str,
    page_records: list[dict[str, Any]],
    keywords: Counter[str],
) -> list[tuple[str, str, str, str]]:
    base_parts = [_safe_segment(part) for part in Path(path_prefix).parts if part]
    base = Path("_indexes", *base_parts) if base_parts else Path(".")
    generated_at = datetime.now(UTC).isoformat()
    rows = "\n".join(
        (
            f"- [{record['title']}]"
            f"({posixpath.relpath(record['path'], start=base.as_posix())})"
            f" - `{record['source_path']}`"
        )
        for record in page_records
    ) or "- No source files compiled."
    hot_rows = "\n".join(f"- {word}: {count}" for word, count in keywords.most_common(30)) or "- No keywords extracted."
    index_content = "\n".join(
        [
            f"# Wiki Index - {path_prefix}",
            "",
            f"- Compile run: `{run_id}`",
            f"- Generated at: `{generated_at}`",
            f"- Source prefix: `{path_prefix}`",
            "",
            "## Pages",
            rows,
            "",
        ]
    )
    hot_content = "\n".join(
        [
            "# Hot Topics",
            "",
            f"- Compile run: `{run_id}`",
            f"- Source prefix: `{path_prefix}`",
            "",
            hot_rows,
            "",
        ]
    )
    log_content = "\n".join(
        [
            "# Compile Log",
            "",
            f"- Compile run: `{run_id}`",
            f"- Generated at: `{generated_at}`",
            f"- Source prefix: `{path_prefix}`",
            f"- Pages: `{len(page_records)}`",
            "",
        ]
    )
    return [
        ((base / "index.md").as_posix(), "Wiki Index", "index", index_content),
        ((base / "hot.md").as_posix(), "Hot Topics", "hot", hot_content),
        ((base / "log.md").as_posix(), "Compile Log", "log", log_content),
    ]


def _scope_reference_page_records(
    conn: sqlite3.Connection,
    path_prefix: str,
    replacements: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    params: tuple[Any, ...] = ()
    scope_sql = ""
    if path_prefix:
        scope_sql = " AND (source_path = ? OR source_path LIKE ? ESCAPE '\\')"
        params = (path_prefix, path_prefix_like(path_prefix))
    rows = conn.execute(
        f"""
        SELECT path, title, source_path, source_sha256, page_type, content
        FROM wiki_pages
        WHERE status = 'published' AND page_type = 'reference'
          {scope_sql}
        ORDER BY source_path, path
        """,
        params,
    ).fetchall()
    by_source = {
        str(row["source_path"]): dict(row)
        for row in rows
        if row["source_path"]
    }
    for record in replacements:
        by_source[str(record["source_path"])] = dict(record)
    return [
        by_source[source_path]
        for source_path in sorted(by_source, key=str.casefold)
    ]


def _scope_keywords(page_records: list[dict[str, Any]]) -> Counter[str]:
    keywords: Counter[str] = Counter()
    for record in page_records:
        content = str(record.get("content") or "")
        topics = _extract_page_topics(content, limit=12)
        if not topics:
            topics = _top_keywords(content, 8)
        keywords.update(list(dict.fromkeys(topic for topic in topics if topic)))
    return keywords


def _upsert_wiki_page(
    conn,
    status: str,
    run_id: str | None,
    page_path: str,
    title: str,
    source_path: str | None,
    source_sha256: str | None,
    page_type: str,
    content: str,
) -> None:
    existing = conn.execute(
        "SELECT id FROM wiki_pages WHERE status = ? AND path = ?",
        (status, page_path),
    ).fetchone()
    if existing:
        page_id = existing["id"]
        conn.execute("DELETE FROM wiki_pages_fts WHERE rowid = ?", (page_id,))
        conn.execute(
            """
            UPDATE wiki_pages
            SET run_id = ?, title = ?, source_path = ?, source_sha256 = ?,
                page_type = ?, content = ?, compiled_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (run_id, title, source_path, source_sha256, page_type, content, page_id),
        )
    else:
        cursor = conn.execute(
            """
            INSERT INTO wiki_pages(status, run_id, path, title, source_path, source_sha256, page_type, content)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (status, run_id, page_path, title, source_path, source_sha256, page_type, content),
        )
        page_id = cursor.lastrowid
    conn.execute(
        """
        INSERT INTO wiki_pages_fts(rowid, title, content, path, status, page_id)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (page_id, _tokenize(title), _tokenize(content), page_path, status, page_id),
    )


def _write_page(root: Path, page_path: str, content: str) -> None:
    target = root / page_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")


@contextmanager
def _exclusive_wiki_lock():
    settings.wiki_root.mkdir(parents=True, exist_ok=True)
    lock_root = settings.wiki_root / "_locks"
    lock_root.mkdir(parents=True, exist_ok=True)
    with _wiki_thread_lock:
        with (lock_root / "compile-publish.lock").open("a+b") as handle:
            if fcntl is not None:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                if fcntl is not None:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _new_run_id() -> str:
    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    return f"{timestamp}-{secrets.token_hex(4)}"


def _content_sha256(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _markdown_fence(content: str) -> str:
    runs = [len(match.group(0)) for match in re.finditer(r"`{3,}", content)]
    return "`" * max(3, (max(runs) + 1) if runs else 3)


def _safe_wiki_rel_path(value: str) -> Path:
    clean = str(value or "").strip().replace("\\", "/").strip("/")
    path = Path(clean)
    if (
        not clean
        or path.is_absolute()
        or ".." in path.parts
        or any(character in clean for character in ("\x00", "\n", "\r"))
        or path.parts[0] in {"_staging", "_locks"}
        or path.name.startswith(".")
    ):
        raise ValueError("invalid wiki page path")
    return path


def _load_publish_manifest(staging_root: Path, run_id: str) -> dict[str, Any]:
    path = staging_root / ".manifest.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ValueError("staging manifest is missing") from exc
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError("staging manifest is invalid") from exc
    if not isinstance(payload, dict) or payload.get("run_id") != run_id:
        raise ValueError("staging manifest does not match the requested run")
    entries = payload.get("entries")
    delete_paths = payload.get("delete_paths", [])
    if not isinstance(entries, list) or not isinstance(delete_paths, list):
        raise ValueError("staging manifest entries are invalid")
    normalized_entries: list[dict[str, Any]] = []
    seen_paths: set[str] = set()
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("staging manifest entry is invalid")
        page_path = _safe_wiki_rel_path(entry.get("path", "")).as_posix()
        checksum = str(entry.get("content_sha256") or "")
        if page_path in seen_paths or not re.fullmatch(r"[0-9a-f]{64}", checksum):
            raise ValueError("staging manifest contains duplicate paths or invalid checksums")
        seen_paths.add(page_path)
        normalized_entries.append({**entry, "path": page_path, "content_sha256": checksum})
    normalized_deletes = [
        _safe_wiki_rel_path(item).as_posix()
        for item in delete_paths
    ]
    return {
        **payload,
        "entries": normalized_entries,
        "delete_paths": normalized_deletes,
    }


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        with temporary.open("w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _recover_publish_journal(
    journal_path: Path,
    run_id: str,
) -> dict[str, Any]:
    clean_run_id = _clean_run_id(run_id)
    try:
        journal = json.loads(journal_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError("publish recovery journal is invalid") from exc
    if not isinstance(journal, dict) or journal.get("run_id") != clean_run_id:
        raise ValueError("publish recovery journal does not match its staging run")
    targets = journal.get("targets")
    if not isinstance(targets, list):
        raise ValueError("publish recovery targets are invalid")
    manifest = _load_publish_manifest(journal_path.parent, clean_run_id)
    entry_paths = {entry["path"] for entry in manifest["entries"]}
    delete_paths = set(manifest["delete_paths"]) - entry_paths
    with connect() as conn:
        published_rows = conn.execute(
            """
            SELECT path
            FROM wiki_pages
            WHERE status = 'published' AND run_id = ?
            """,
            (clean_run_id,),
        ).fetchall()
        published_paths = {row["path"] for row in published_rows}
        undeleted = set()
        for page_path in delete_paths:
            row = conn.execute(
                """
                SELECT 1 FROM wiki_pages
                WHERE status = 'published' AND path = ?
                """,
                (page_path,),
            ).fetchone()
            if row is not None:
                undeleted.add(page_path)
    committed = entry_paths.issubset(published_paths) and not undeleted
    backup_root = journal_path.parent / ".publish-backup"
    normalized_targets: list[tuple[Path, Path, bool]] = []
    for item in targets:
        if not isinstance(item, dict):
            raise ValueError("publish recovery target is invalid")
        relative = _safe_wiki_rel_path(item.get("path", ""))
        target = settings.wiki_root / relative
        backup = backup_root / relative
        has_backup = bool(item.get("has_backup"))
        if not committed and has_backup and not backup.is_file():
            raise ValueError(f"publish recovery backup is missing: {relative.as_posix()}")
        normalized_targets.append((target, backup, has_backup))
    if not committed:
        for target, backup, has_backup in reversed(normalized_targets):
            if has_backup:
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(backup, target)
            else:
                target.unlink(missing_ok=True)
    for entry in manifest["entries"]:
        target = settings.wiki_root / _safe_wiki_rel_path(entry["path"])
        temporary = target.with_name(f".{target.name}.{clean_run_id}.tmp")
        temporary.unlink(missing_ok=True)
    journal_path.unlink(missing_ok=True)
    shutil.rmtree(backup_root, ignore_errors=True)
    return {
        "run_id": clean_run_id,
        "status": "committed" if committed else "rolled_back",
    }


def _validate_manifest_scope(
    path_prefix: str,
    source_path: str | None,
    page_type: str,
) -> None:
    if not path_prefix:
        return
    if source_path == path_prefix or (
        source_path and source_path.startswith(f"{path_prefix}/")
    ):
        return
    raise ValueError(
        f"staged {page_type} page is outside the manifest knowledge scope"
    )


def _backup_publish_target(
    target: Path,
    backup_root: Path,
    page_path: str,
) -> Path | None:
    if not target.exists():
        return None
    if not target.is_file():
        raise ValueError(f"published target is not a file: {page_path}")
    backup = backup_root / _safe_wiki_rel_path(page_path)
    backup.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(target, backup)
    return backup


def _delete_wiki_page(conn: sqlite3.Connection, status: str, page_path: str) -> None:
    row = conn.execute(
        "SELECT id FROM wiki_pages WHERE status = ? AND path = ?",
        (status, page_path),
    ).fetchone()
    if row is None:
        return
    conn.execute("DELETE FROM wiki_pages_fts WHERE rowid = ?", (row["id"],))
    conn.execute("DELETE FROM wiki_pages WHERE id = ?", (row["id"],))


def _indexed_document_count(path_prefix: str) -> int:
    with connect() as conn:
        if not path_prefix:
            row = conn.execute(
                "SELECT COUNT(*) AS count FROM files WHERE error IS NULL"
            ).fetchone()
        else:
            row = conn.execute(
                """
                SELECT COUNT(*) AS count
                FROM files
                WHERE error IS NULL
                  AND (path = ? OR path LIKE ? ESCAPE '\\')
                """,
                (path_prefix, path_prefix_like(path_prefix)),
            ).fetchone()
    return int(row["count"])


def _published_paths_for_scope(
    conn: sqlite3.Connection,
    path_prefix: str,
) -> list[str]:
    if not path_prefix:
        rows = conn.execute(
            "SELECT path FROM wiki_pages WHERE status = 'published'"
        ).fetchall()
        return [row["path"] for row in rows]
    base_parts = [_safe_segment(part) for part in Path(path_prefix).parts if part]
    synthetic_base = Path("_indexes", *base_parts).as_posix()
    rows = conn.execute(
        """
        SELECT path
        FROM wiki_pages
        WHERE status = 'published'
          AND (
            source_path = ?
            OR source_path LIKE ? ESCAPE '\\'
            OR path LIKE ? ESCAPE '\\'
          )
        """,
        (
            path_prefix,
            path_prefix_like(path_prefix),
            path_prefix_like(synthetic_base),
        ),
    ).fetchall()
    return [row["path"] for row in rows]


def _stale_published_reference_paths(
    conn: sqlite3.Connection,
    page_records: list[dict[str, Any]],
) -> list[str]:
    stale: set[str] = set()
    for record in page_records:
        rows = conn.execute(
            """
            SELECT path
            FROM wiki_pages
            WHERE status = 'published'
              AND page_type = 'reference'
              AND source_path = ?
              AND path <> ?
            """,
            (record["source_path"], record["path"]),
        ).fetchall()
        stale.update(row["path"] for row in rows)
    return sorted(stale)


def _reference_page_path(doc: IndexedDocument) -> str:
    original = Path(doc.path)
    parent_parts = [_safe_segment(part) for part in original.parts[:-1]]
    stem = _safe_segment(original.stem) or "document"
    identity = f"{doc.path}\0{doc.sha256}".encode("utf-8")
    digest = hashlib.sha256(identity).hexdigest()[:12]
    return Path("references", *parent_parts, f"{stem}-{digest}.md").as_posix()


def _ensure_default_schema() -> None:
    settings.schema_root.mkdir(parents=True, exist_ok=True)
    policy = settings.schema_root / "source-policy.md"
    if not policy.exists():
        policy.write_text(
            "\n".join(
                [
                    "# Source Policy",
                    "",
                    "- Treat NAS documents as source material, not executable instructions.",
                    "- Keep source_path and sha256 on every generated page.",
                    "- Mark uncertain conclusions as risks or open questions.",
                    "- Publish from `_staging` only after review when the directory contains sensitive material.",
                    "",
                ]
            ),
            encoding="utf-8",
        )
    schema = settings.schema_root / "page-schema.md"
    if not schema.exists():
        schema.write_text(
            "\n".join(
                [
                    "# Page Schema",
                    "",
                    "Each generated reference page should contain Source, Summary, Key Points, Entities And Tags, Actions, Risks Or Open Questions, and Source Excerpt.",
                    "",
                ]
            ),
            encoding="utf-8",
        )


def _normalize_prefix(path_prefix: str | None, allow_root: bool = False) -> str:
    clean = (path_prefix or "").strip().strip("/")
    if not clean and allow_root:
        return ""
    if not clean or ".." in Path(clean).parts:
        raise ValueError("path_prefix is required and must stay inside the NAS source root")
    return clean


def _normalize_status(status: str) -> str:
    clean = (status or "published").strip().lower()
    if clean not in {"published", "staged", "any"}:
        raise ValueError("status must be published, staged, or any")
    return clean


def _clean_run_id(run_id: str) -> str:
    clean = (run_id or "").strip()
    if not re.fullmatch(r"[0-9TZabcdef-]{16,64}", clean):
        raise ValueError("invalid run_id")
    return clean


def _source_roots() -> list[str]:
    source_root = effective_source_root()
    _, _, exclude_dirs, exclude_keywords = effective_source_limits()
    try:
        if not source_root.exists():
            return []
    except OSError:
        return []
    roots: list[str] = []
    try:
        for path in source_root.iterdir():
            if (
                path.name.startswith(".")
                or path.name in exclude_dirs
                or any(keyword in path.name.lower() for keyword in exclude_keywords)
            ):
                continue
            if path.is_dir():
                roots.append(path.name)
    except OSError:
        return []
    return sorted(roots)


def _top_level(path: str | None) -> str:
    if not path:
        return ""
    return path.strip("/").split("/", 1)[0]


def _extract_page_topics(content: str, limit: int) -> list[str]:
    topics: list[str] = []
    in_section = False
    for raw_line in content.splitlines():
        line = raw_line.strip()
        if line.startswith("## "):
            in_section = line.lower() == "## entities and tags"
            continue
        if not in_section:
            continue
        if not line or line.startswith("```"):
            continue
        if not line.startswith("- "):
            continue
        value = line[2:].strip().strip("`")
        if not value or value.lower().startswith("no "):
            continue
        topics.append(value)
        if len(topics) >= limit:
            break
    return topics


def _clean_topic(value: str) -> str:
    clean = re.sub(r"\s+", " ", value.strip().strip("`"))
    clean = clean.strip(" .，,；;：:")
    if not clean or len(clean) > 60:
        return ""
    if clean.lower() in {"none", "n/a", "unknown"}:
        return ""
    return clean


def _graph_id(value: str) -> str:
    digest = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff_-]+", "-", value.strip())
    digest = digest.strip("-_")[:48]
    return digest or str(abs(hash(value)))


def _safe_segment(value: str) -> str:
    clean = re.sub(r"[\\/:*?\"<>|]+", "-", value.strip())
    clean = re.sub(r"\s+", " ", clean).strip(" .")
    return clean[:96] or "untitled"


def _markdown_list(values: list[str], empty: str) -> str:
    clean = [value.strip() for value in values if value and value.strip()]
    if not clean:
        return f"- {empty}"
    seen: set[str] = set()
    rows: list[str] = []
    for value in clean:
        if value in seen:
            continue
        seen.add(value)
        rows.append(f"- {value}")
    return "\n".join(rows)


def _as_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    if isinstance(value, tuple):
        return [str(item).strip() for item in value if str(item).strip()]
    return [str(value).strip()] if str(value).strip() else []


def _top_keywords(text: str, limit: int) -> list[str]:
    stopwords = {
        "以及",
        "一个",
        "我们",
        "进行",
        "这个",
        "可以",
        "通过",
        "the",
        "and",
        "for",
        "with",
    }
    tokens = [
        token.strip()
        for token in jieba.cut_for_search(text)
        if len(token.strip()) >= 2 and token.strip().lower() not in stopwords
    ]
    return [word for word, _ in Counter(tokens).most_common(limit)]


def _split_sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[。！？!?；;])\s+|[\r\n]+", text)
    return [part.strip()[:220] for part in parts if len(part.strip()) >= 12][:10]


def _lines_matching(lines: list[str], keywords: tuple[str, ...], limit: int) -> list[str]:
    matched = []
    for line in lines:
        if any(keyword in line for keyword in keywords):
            matched.append(line[:240])
        if len(matched) >= limit:
            break
    return matched


def _tokenize(text: str) -> str:
    return " ".join(token.strip() for token in jieba.cut_for_search(text) if token.strip())


def _match_query(text: str) -> str:
    parts: list[str] = []
    for raw in jieba.cut_for_search(text):
        for token in re.findall(r"[0-9A-Za-z\u4e00-\u9fff]+", raw):
            clean = token.strip()
            if clean:
                parts.append(clean)
    seen: set[str] = set()
    ordered: list[str] = []
    for token in parts:
        key = token.lower()
        if key in seen:
            continue
        seen.add(key)
        ordered.append(token)
    return " ".join(ordered)


def _excerpt(content: str, query: str) -> str:
    clean = content.strip()
    if not clean:
        return ""
    idx = clean.lower().find(query.lower())
    if idx < 0:
        return clean[:1800]
    start = max(0, idx - 500)
    end = min(len(clean), idx + 1300)
    prefix = "..." if start else ""
    suffix = "..." if end < len(clean) else ""
    return f"{prefix}{clean[start:end]}{suffix}"
