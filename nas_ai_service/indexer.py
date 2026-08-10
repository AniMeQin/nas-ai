from __future__ import annotations

import hashlib
import logging
import os
import re
import sqlite3
import time
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

import jieba

from .config import settings
from .control_db import ClosingConnection
from .extractors import extract_text, iter_supported_files
from .remote_sources import index_prefix, strip_index_prefix
from .runtime_config import (
    configured_source,
    effective_source_limits,
    effective_source_root,
    source_limits_for,
    source_root_for,
)


logger = logging.getLogger(__name__)


SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS files (
  id INTEGER PRIMARY KEY,
  path TEXT NOT NULL UNIQUE,
  suffix TEXT NOT NULL,
  size INTEGER NOT NULL,
  mtime REAL NOT NULL,
  sha256 TEXT NOT NULL,
  indexed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  error TEXT
);
CREATE TABLE IF NOT EXISTS chunks (
  id INTEGER PRIMARY KEY,
  file_id INTEGER NOT NULL REFERENCES files(id) ON DELETE CASCADE,
  chunk_no INTEGER NOT NULL,
  content TEXT NOT NULL
);
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts
USING fts5(content, path, chunk_id UNINDEXED, tokenize='unicode61');
CREATE INDEX IF NOT EXISTS idx_files_path ON files(path);
CREATE TABLE IF NOT EXISTS wiki_pages (
  id INTEGER PRIMARY KEY,
  status TEXT NOT NULL,
  run_id TEXT,
  path TEXT NOT NULL,
  title TEXT NOT NULL,
  source_path TEXT,
  source_sha256 TEXT,
  page_type TEXT NOT NULL,
  content TEXT NOT NULL,
  compiled_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE(status, path)
);
CREATE VIRTUAL TABLE IF NOT EXISTS wiki_pages_fts
USING fts5(title, content, path, status UNINDEXED, page_id UNINDEXED, tokenize='unicode61');
CREATE INDEX IF NOT EXISTS idx_wiki_pages_status_path ON wiki_pages(status, path);
CREATE INDEX IF NOT EXISTS idx_wiki_pages_source ON wiki_pages(source_path);
CREATE TABLE IF NOT EXISTS index_schema_meta (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
"""

_WIKI_FTS_ROWID_MIGRATION = "wiki_fts_rowid_v1"


@dataclass
class IndexStats:
    scanned: int = 0
    indexed: int = 0
    skipped: int = 0
    failed: int = 0
    deferred_failed: int = 0
    deleted: int = 0
    timed_out: bool = False
    resume_after: str = ""
    last_path: str = ""


@dataclass(frozen=True)
class ScopePruneStats:
    scopes: tuple[str, ...]
    files_deleted: int = 0
    chunks_deleted: int = 0
    wiki_pages_deleted: int = 0


def connect() -> sqlite3.Connection:
    settings.index_db.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(settings.index_db, factory=ClosingConnection)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    _migrate_wiki_fts_rowids(conn)
    return conn


def _migrate_wiki_fts_rowids(conn: sqlite3.Connection) -> None:
    migrated = conn.execute(
        "SELECT 1 FROM index_schema_meta WHERE key = ?",
        (_WIKI_FTS_ROWID_MIGRATION,),
    ).fetchone()
    if migrated:
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        migrated = conn.execute(
            "SELECT 1 FROM index_schema_meta WHERE key = ?",
            (_WIKI_FTS_ROWID_MIGRATION,),
        ).fetchone()
        if migrated:
            conn.commit()
            return
        conn.execute(
            """
            CREATE TEMP TABLE wiki_fts_rebuild AS
            SELECT f.page_id, f.title, f.content, f.path, f.status
            FROM wiki_pages_fts AS f
            JOIN wiki_pages AS p ON p.id = f.page_id
            """
        )
        conn.execute("DELETE FROM wiki_pages_fts")
        conn.execute(
            """
            INSERT INTO wiki_pages_fts(rowid, title, content, path, status, page_id)
            SELECT page_id, title, content, path, status, page_id
            FROM wiki_fts_rebuild
            """
        )
        missing_pages = conn.execute(
            """
            SELECT p.id, p.title, p.content, p.path, p.status
            FROM wiki_pages AS p
            LEFT JOIN wiki_pages_fts AS f ON f.rowid = p.id
            WHERE f.rowid IS NULL
            """
        ).fetchall()
        for page in missing_pages:
            conn.execute(
                """
                INSERT INTO wiki_pages_fts(rowid, title, content, path, status, page_id)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    page["id"],
                    _tokenize(page["title"]),
                    _tokenize(page["content"]),
                    page["path"],
                    page["status"],
                    page["id"],
                ),
            )
        conn.execute("DROP TABLE wiki_fts_rebuild")
        conn.execute(
            "INSERT INTO index_schema_meta(key, value) VALUES (?, ?)",
            (_WIKI_FTS_ROWID_MIGRATION, "complete"),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def reindex(
    full: bool = False,
    path_prefix: str | None = None,
    max_seconds: int | None = None,
    source_config: dict | None = None,
    resume_after: str | None = None,
    retry_failed: bool = False,
) -> IndexStats:
    selected_source = source_config or configured_source()
    source_root = (
        source_root_for(selected_source) if selected_source else effective_source_root()
    ).resolve()
    if not source_root.exists() or not source_root.is_dir():
        raise ValueError("source root does not exist or is not a directory")
    if not os.access(source_root, os.R_OK | os.X_OK):
        raise ValueError("source root is not readable")
    if selected_source and not selected_source.get("enabled"):
        raise ValueError("source is disabled")
    if (
        selected_source
        and selected_source.get("source_type") == "local_mount"
        and selected_source.get("read_only_required")
        and os.access(source_root, os.W_OK)
    ):
        raise ValueError(
            "source root is writable while read-only enforcement is enabled; "
            "fix the mount or explicitly disable the requirement"
        )
    scan_root, normalized_prefix = _resolve_scan_root(path_prefix, source_root=source_root)
    if not scan_root.exists() or not scan_root.is_dir():
        raise ValueError("path_prefix does not exist or is not a directory")
    if not os.access(scan_root, os.R_OK | os.X_OK):
        raise ValueError("path_prefix is not readable")
    max_file_mb, max_extract_chars, exclude_dirs, exclude_keywords = (
        source_limits_for(selected_source) if selected_source else effective_source_limits()
    )
    storage_scope = (
        index_prefix(selected_source, normalized_prefix)
        if selected_source
        else normalized_prefix
    )
    clean_resume = "" if full else str(resume_after or "").strip().strip("/")
    scan_start_after = _scan_resume_path(
        clean_resume,
        normalized_prefix,
        selected_source,
    )
    stats = IndexStats(resume_after=clean_resume)
    deadline = time.monotonic() + max_seconds if max_seconds and max_seconds > 0 else None
    seen_paths: set[str] = set()
    scan_errors: list[OSError] = []
    with connect() as conn:
        scan_options = {"on_error": scan_errors.append}
        if scan_start_after:
            scan_options["start_after"] = scan_start_after
        for path in iter_supported_files(
            scan_root,
            max_file_mb,
            exclude_dirs,
            exclude_keywords,
            **scan_options,
        ):
            if deadline and time.monotonic() >= deadline:
                stats.timed_out = True
                break
            stats.scanned += 1
            relative_path = path.relative_to(source_root.resolve()).as_posix()
            rel_path = (
                index_prefix(selected_source, relative_path)
                if selected_source
                else relative_path
            )
            stats.last_path = rel_path
            seen_paths.add(rel_path)
            existing = None
            digest = ""
            try:
                file_stat = path.stat()
                existing = conn.execute(
                    "SELECT id, size, mtime, sha256, error FROM files WHERE path = ?",
                    (rel_path,),
                ).fetchone()
                if (
                    existing
                    and existing["size"] == file_stat.st_size
                    and _same_mtime(existing["mtime"], file_stat.st_mtime)
                    and not settings.hash_on_unchanged
                    and not full
                ):
                    if existing["error"] and not retry_failed:
                        stats.deferred_failed += 1
                        stats.skipped += 1
                        continue
                    if not existing["error"]:
                        stats.skipped += 1
                        continue
                digest = _sha256(path)
                if (
                    existing
                    and existing["error"]
                    and existing["size"] == file_stat.st_size
                    and existing["sha256"]
                    and existing["sha256"] == digest
                    and not retry_failed
                    and not full
                ):
                    stats.deferred_failed += 1
                    stats.skipped += 1
                    continue
                if (
                    existing
                    and not existing["error"]
                    and existing["size"] == file_stat.st_size
                    and existing["sha256"] == digest
                    and not full
                ):
                    _upsert_file(conn, rel_path, path.suffix.lower(), file_stat.st_size, file_stat.st_mtime, digest, None)
                    stats.skipped += 1
                    continue

                text = extract_text(path, max_chars=max_extract_chars)
                chunks = list(_chunk_text(text, settings.chunk_chars, settings.chunk_overlap))
                file_id = _upsert_file(conn, rel_path, path.suffix.lower(), file_stat.st_size, file_stat.st_mtime, digest, None)
                _delete_chunks_for_file(conn, file_id, rel_path)
                for idx, chunk in enumerate(chunks):
                    cursor = conn.execute(
                        "INSERT INTO chunks(file_id, chunk_no, content) VALUES (?, ?, ?)",
                        (file_id, idx, chunk),
                    )
                    chunk_id = cursor.lastrowid
                    conn.execute(
                        """
                        INSERT INTO chunks_fts(rowid, content, path, chunk_id)
                        VALUES (?, ?, ?, ?)
                        """,
                        (chunk_id, _tokenize(chunk), rel_path, chunk_id),
                    )
                stats.indexed += 1
            except Exception as exc:  # noqa: BLE001 - indexers should keep going per file.
                stats.failed += 1
                logger.warning("document extraction failed for %s: %s", rel_path, exc)
                file_id = int(existing["id"]) if existing else None
                try:
                    file_stat = path.stat()
                    file_id = _upsert_file(
                        conn,
                        rel_path,
                        path.suffix.lower(),
                        file_stat.st_size,
                        file_stat.st_mtime,
                        digest or (str(existing["sha256"]) if existing else ""),
                        str(exc)[:1000],
                    )
                except OSError:
                    if file_id is not None:
                        conn.execute(
                            "UPDATE files SET error = ?, indexed_at = CURRENT_TIMESTAMP WHERE id = ?",
                            (str(exc)[:1000], file_id),
                        )
                if file_id is not None:
                    _delete_chunks_for_file(conn, file_id, rel_path)
                    _delete_wiki_pages_for_source(conn, rel_path)
        stats.failed += len(scan_errors)
        if not stats.timed_out and not scan_errors and not clean_resume:
            stats.deleted += _remove_missing_files(conn, storage_scope, seen_paths)
        conn.commit()
    return stats


def search(query: str, limit: int = 10, path_prefix: str | None = None) -> list[dict]:
    clean_scope = _normalize_search_prefix(path_prefix)
    scope_sql = ""
    scope_params: tuple[str, ...] = ()
    if clean_scope:
        scope_sql = " AND (f.path = ? OR f.path LIKE ? ESCAPE '\\')"
        scope_params = (clean_scope, path_prefix_like(clean_scope))
    tokens = _match_query(query)
    clean_query = query.strip().strip("/")
    like = f"%{query}%"
    path_like = f"%{clean_query}%" if clean_query else like
    prefix_like = f"{clean_query}/%" if clean_query else ""
    looks_like_path = "/" in query or "\\" in query
    rows = []
    with connect() as conn:
        if looks_like_path and clean_query:
            rows = conn.execute(
                f"""
                SELECT
                    f.path,
                    c.chunk_no,
                    c.content,
                    CASE
                        WHEN f.path = ? THEN 0
                        WHEN f.path LIKE ? THEN 1
                        ELSE 2
                    END AS score
                FROM chunks c
                JOIN files f ON f.id = c.file_id
                WHERE (f.path = ? OR f.path LIKE ?)
                  {scope_sql}
                ORDER BY score, f.path, c.chunk_no
                LIMIT ?
                """,
                (
                    clean_query,
                    prefix_like,
                    clean_query,
                    prefix_like,
                    *scope_params,
                    limit,
                ),
            ).fetchall()
            if not rows:
                return []
        if not rows and tokens:
            try:
                rows = conn.execute(
                    f"""
                    SELECT f.path, c.chunk_no, c.content, bm25(chunks_fts) AS score
                    FROM chunks_fts
                    JOIN chunks c ON c.id = chunks_fts.chunk_id
                    JOIN files f ON f.id = c.file_id
                    WHERE chunks_fts MATCH ?
                      {scope_sql}
                    ORDER BY score
                    LIMIT ?
                    """,
                    (tokens, *scope_params, limit),
                ).fetchall()
            except sqlite3.OperationalError:
                rows = []
        if not rows:
            rows = conn.execute(
                f"""
                SELECT
                    f.path,
                    c.chunk_no,
                    c.content,
                    CASE
                        WHEN f.path = ? THEN 0
                        WHEN ? <> '' AND f.path LIKE ? THEN 1
                        WHEN f.path LIKE ? THEN 2
                        ELSE 3
                    END AS score
                FROM chunks c
                JOIN files f ON f.id = c.file_id
                WHERE (c.content LIKE ? OR f.path LIKE ?)
                  {scope_sql}
                ORDER BY score, f.path, c.chunk_no
                LIMIT ?
                """,
                (
                    clean_query,
                    prefix_like,
                    prefix_like,
                    path_like,
                    like,
                    path_like,
                    *scope_params,
                    limit,
                ),
            ).fetchall()
        return [
            {
                "path": row["path"],
                "chunk_no": row["chunk_no"],
                "score": row["score"],
                "content": row["content"][:1800],
            }
            for row in rows
        ]


def _normalize_search_prefix(path_prefix: str | None) -> str:
    clean = (path_prefix or "").strip().strip("/")
    if clean and ".." in Path(clean).parts:
        raise ValueError("invalid path_prefix")
    return clean


def path_prefix_like(path_prefix: str) -> str:
    """Return a SQL LIKE pattern for descendants without treating path text as wildcards."""
    escaped = path_prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"{escaped}/%"


def summary(path_prefixes: Iterable[str] | None = None) -> dict:
    scopes = (
        None
        if path_prefixes is None
        else normalize_scope_prefixes(path_prefixes)
    )
    files_scope, files_params = _scope_predicate("path", scopes)
    chunks_scope, chunks_params = _scope_predicate("f.path", scopes)
    wiki_scope, wiki_params = _scope_predicate(
        "COALESCE(source_path, '')",
        scopes,
    )
    with connect() as conn:
        files = conn.execute(
            f"SELECT COUNT(*) AS n FROM files WHERE {files_scope}",
            files_params,
        ).fetchone()["n"]
        chunks = conn.execute(
            f"""
            SELECT COUNT(*) AS n
            FROM chunks c
            JOIN files f ON f.id = c.file_id
            WHERE {chunks_scope}
            """,
            chunks_params,
        ).fetchone()["n"]
        failures = conn.execute(
            f"""
            SELECT COUNT(*) AS n
            FROM files
            WHERE error IS NOT NULL AND {files_scope}
            """,
            files_params,
        ).fetchone()["n"]
        wiki_published = conn.execute(
            f"""
            SELECT COUNT(*) AS n
            FROM wiki_pages
            WHERE status = 'published' AND {wiki_scope}
            """,
            wiki_params,
        ).fetchone()["n"]
        wiki_staged = conn.execute(
            f"""
            SELECT COUNT(*) AS n
            FROM wiki_pages
            WHERE status = 'staged' AND {wiki_scope}
            """,
            wiki_params,
        ).fetchone()["n"]
    return {
        "source_root": str(effective_source_root()),
        "wiki_root": str(settings.wiki_root),
        "index_db": str(settings.index_db),
        "scope_prefixes": None if scopes is None else list(scopes),
        "files": files,
        "chunks": chunks,
        "failures": failures,
        "wiki_published": wiki_published,
        "wiki_staged": wiki_staged,
    }


def normalize_scope_prefixes(path_prefixes: Iterable[str]) -> tuple[str, ...]:
    normalized: set[str] = set()
    for value in path_prefixes:
        clean = str(value or "").strip().strip("/")
        if clean and ".." in Path(clean).parts:
            raise ValueError("invalid path_prefix")
        if not clean:
            return ("",)
        normalized.add(clean)
    collapsed: list[str] = []
    for scope in sorted(normalized, key=lambda item: (len(Path(item).parts), item.casefold())):
        if any(scope == parent or scope.startswith(f"{parent}/") for parent in collapsed):
            continue
        collapsed.append(scope)
    return tuple(collapsed)


def prune_outside_scopes(path_prefixes: Iterable[str]) -> ScopePruneStats:
    scopes = normalize_scope_prefixes(path_prefixes)
    files_scope, files_params = _scope_predicate("path", scopes)
    chunks_scope, chunks_params = _scope_predicate("f.path", scopes)
    wiki_scope, wiki_params = _scope_predicate(
        "COALESCE(source_path, '')",
        scopes,
    )
    outside_files = f"NOT ({files_scope})"
    outside_chunks = f"NOT ({chunks_scope})"
    outside_wiki = f"NOT ({wiki_scope})"
    removed_page_paths: set[str] = set()
    with connect() as conn:
        files_deleted = int(
            conn.execute(
                f"SELECT COUNT(*) AS n FROM files WHERE {outside_files}",
                files_params,
            ).fetchone()["n"]
        )
        chunks_deleted = int(
            conn.execute(
                f"""
                SELECT COUNT(*) AS n
                FROM chunks c
                JOIN files f ON f.id = c.file_id
                WHERE {outside_chunks}
                """,
                chunks_params,
            ).fetchone()["n"]
        )
        stale_pages = conn.execute(
            f"""
            SELECT id, path
            FROM wiki_pages
            WHERE {outside_wiki}
            """,
            wiki_params,
        ).fetchall()
        wiki_pages_deleted = len(stale_pages)
        if chunks_deleted:
            conn.execute(
                f"""
                DELETE FROM chunks_fts
                WHERE rowid IN (
                  SELECT c.id
                  FROM chunks c
                  JOIN files f ON f.id = c.file_id
                  WHERE {outside_chunks}
                )
                """,
                chunks_params,
            )
            conn.execute(
                f"""
                DELETE FROM chunks
                WHERE file_id IN (
                  SELECT id FROM files WHERE {outside_files}
                )
                """,
                files_params,
            )
        if files_deleted:
            conn.execute(
                f"DELETE FROM files WHERE {outside_files}",
                files_params,
            )
        if wiki_pages_deleted:
            conn.execute(
                f"""
                DELETE FROM wiki_pages_fts
                WHERE rowid IN (
                  SELECT id FROM wiki_pages WHERE {outside_wiki}
                )
                """,
                wiki_params,
            )
            conn.execute(
                f"DELETE FROM wiki_pages WHERE {outside_wiki}",
                wiki_params,
            )
            remaining_paths = {
                str(row["path"])
                for row in conn.execute(
                    "SELECT DISTINCT path FROM wiki_pages"
                ).fetchall()
            }
            removed_page_paths = {
                str(row["path"])
                for row in stale_pages
                if str(row["path"]) not in remaining_paths
            }
        conn.commit()
    for page_path in removed_page_paths:
        _remove_generated_page(page_path)
    return ScopePruneStats(
        scopes=scopes,
        files_deleted=files_deleted,
        chunks_deleted=chunks_deleted,
        wiki_pages_deleted=wiki_pages_deleted,
    )


def _scope_predicate(
    column: str,
    scopes: tuple[str, ...] | None,
) -> tuple[str, tuple[str, ...]]:
    if scopes is None or "" in scopes:
        return "1 = 1", ()
    if not scopes:
        return "0 = 1", ()
    clauses: list[str] = []
    params: list[str] = []
    for scope in scopes:
        clauses.append(f"({column} = ? OR {column} LIKE ? ESCAPE '\\')")
        params.extend((scope, path_prefix_like(scope)))
    return f"({' OR '.join(clauses)})", tuple(params)


def _upsert_file(conn: sqlite3.Connection, path: str, suffix: str, size: int, mtime: float, sha256: str, error: str | None) -> int:
    conn.execute(
        """
        INSERT INTO files(path, suffix, size, mtime, sha256, error)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(path) DO UPDATE SET
          suffix = excluded.suffix,
          size = excluded.size,
          mtime = excluded.mtime,
          sha256 = excluded.sha256,
          indexed_at = CURRENT_TIMESTAMP,
          error = excluded.error
        """,
        (path, suffix, size, mtime, sha256, error),
    )
    return conn.execute("SELECT id FROM files WHERE path = ?", (path,)).fetchone()["id"]


def _clear_index(conn: sqlite3.Connection, path_prefix: str | None) -> int:
    if path_prefix:
        rows = conn.execute(
            "SELECT id, path FROM files WHERE path = ? OR path LIKE ? ESCAPE '\\'",
            (path_prefix, path_prefix_like(path_prefix)),
        ).fetchall()
    else:
        rows = conn.execute("SELECT id, path FROM files").fetchall()
    for row in rows:
        _delete_file_record(conn, int(row["id"]), row["path"])
    return len(rows)


def _remove_missing_files(
    conn: sqlite3.Connection,
    path_prefix: str | None,
    seen_paths: set[str],
) -> int:
    if path_prefix:
        rows = conn.execute(
            "SELECT id, path FROM files WHERE path = ? OR path LIKE ? ESCAPE '\\'",
            (path_prefix, path_prefix_like(path_prefix)),
        ).fetchall()
    else:
        rows = conn.execute("SELECT id, path FROM files").fetchall()
    missing = [row for row in rows if row["path"] not in seen_paths]
    for row in missing:
        _delete_file_record(conn, int(row["id"]), row["path"])
    return len(missing)


def _delete_file_record(conn: sqlite3.Connection, file_id: int, path: str) -> None:
    _delete_wiki_pages_for_source(conn, path)
    _delete_chunks_for_file(conn, file_id, path)
    conn.execute("DELETE FROM files WHERE id = ?", (file_id,))


def _delete_chunks_for_file(
    conn: sqlite3.Connection,
    file_id: int,
    path: str,
) -> None:
    chunk_ids = [
        int(row["id"])
        for row in conn.execute(
            "SELECT id FROM chunks WHERE file_id = ?",
            (file_id,),
        ).fetchall()
    ]
    if chunk_ids:
        placeholders = ",".join("?" for _ in chunk_ids)
        mapped_rows = conn.execute(
            f"""
            SELECT rowid, chunk_id
            FROM chunks_fts
            WHERE rowid IN ({placeholders})
            """,
            chunk_ids,
        ).fetchall()
        rowids_are_chunk_ids = (
            len(mapped_rows) == len(chunk_ids)
            and all(int(row["rowid"]) == int(row["chunk_id"]) for row in mapped_rows)
        )
        if rowids_are_chunk_ids:
            conn.execute(
                f"DELETE FROM chunks_fts WHERE rowid IN ({placeholders})",
                chunk_ids,
            )
        else:
            # Databases created by older versions may not preserve this mapping.
            conn.execute("DELETE FROM chunks_fts WHERE path = ?", (path,))
    conn.execute("DELETE FROM chunks WHERE file_id = ?", (file_id,))


def _delete_wiki_pages_for_source(conn: sqlite3.Connection, path: str) -> None:
    pages = conn.execute(
        "SELECT id, path FROM wiki_pages WHERE source_path = ?",
        (path,),
    ).fetchall()
    for page in pages:
        conn.execute("DELETE FROM wiki_pages_fts WHERE rowid = ?", (page["id"],))
        conn.execute("DELETE FROM wiki_pages WHERE id = ?", (page["id"],))
        _remove_generated_page(page["path"])


def _remove_generated_page(relative_path: str) -> None:
    wiki_root = settings.wiki_root.resolve()
    target = (wiki_root / relative_path).resolve()
    if wiki_root not in target.parents:
        return
    try:
        target.unlink(missing_ok=True)
    except OSError:
        return


def _resolve_scan_root(path_prefix: str | None, source_root: Path | None = None) -> tuple[Path, str | None]:
    configured_root = source_root or effective_source_root()
    resolved_root = configured_root.resolve()
    if not path_prefix:
        return resolved_root, None
    clean = path_prefix.strip().strip("/")
    if not clean or ".." in Path(clean).parts:
        raise ValueError("invalid path_prefix")
    target = (resolved_root / clean).resolve()
    if resolved_root not in target.parents and target != resolved_root:
        raise ValueError("path_prefix outside source root")
    return target, clean


def _chunk_text(text: str, chunk_chars: int, overlap: int) -> list[str]:
    clean = "\n".join(line.rstrip() for line in text.splitlines())
    if not clean.strip():
        return []
    chunks: list[str] = []
    start = 0
    while start < len(clean):
        end = min(len(clean), start + chunk_chars)
        chunks.append(clean[start:end].strip())
        if end == len(clean):
            break
        start = max(0, end - overlap)
    return [chunk for chunk in chunks if chunk]


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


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


def _same_mtime(db_mtime: float, current_mtime: float, tolerance: float = 1.0) -> bool:
    return abs(db_mtime - current_mtime) < tolerance


def _scan_resume_path(
    resume_after: str,
    normalized_prefix: str,
    selected_source: dict | None,
) -> str:
    if not resume_after:
        return ""
    local_path = (
        str(strip_index_prefix(selected_source, resume_after) or "")
        if selected_source
        else resume_after
    )
    clean_prefix = normalized_prefix.strip().strip("/")
    if not clean_prefix:
        return local_path
    if local_path == clean_prefix:
        return ""
    marker = f"{clean_prefix}/"
    if not local_path.startswith(marker):
        raise ValueError("resume cursor is outside path_prefix")
    return local_path[len(marker) :]
