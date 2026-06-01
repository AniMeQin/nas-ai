from __future__ import annotations

import hashlib
import re
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

import jieba

from .config import settings
from .extractors import extract_text, iter_supported_files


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
"""


@dataclass
class IndexStats:
    scanned: int = 0
    indexed: int = 0
    skipped: int = 0
    failed: int = 0
    timed_out: bool = False
    resume_after: str | None = None


def connect() -> sqlite3.Connection:
    settings.index_db.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(settings.index_db)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn


def reindex(
    full: bool = False,
    path_prefix: str | None = None,
    max_seconds: int | None = None,
    start_after: str | None = None,
) -> IndexStats:
    settings.source_root.mkdir(parents=True, exist_ok=True)
    scan_root, normalized_prefix = _resolve_scan_root(path_prefix)
    stats = IndexStats()
    deadline = time.monotonic() + max_seconds if max_seconds and max_seconds > 0 else None
    resume_after = None if full else _normalize_resume_after(start_after, normalized_prefix)
    with connect() as conn:
        if full:
            _clear_index(conn, normalized_prefix)
        for path in iter_supported_files(
            scan_root,
            settings.max_file_mb,
            settings.exclude_dirs,
            settings.exclude_keywords,
            start_after=resume_after,
        ):
            rel_path = str(path.relative_to(settings.source_root))
            if deadline and time.monotonic() >= deadline:
                stats.timed_out = True
                break
            stats.scanned += 1
            try:
                file_stat = path.stat()
                existing = conn.execute(
                    "SELECT id, size, mtime, sha256 FROM files WHERE path = ?",
                    (rel_path,),
                ).fetchone()
                if existing and existing["size"] == file_stat.st_size and _same_mtime(existing["mtime"], file_stat.st_mtime):
                    stats.skipped += 1
                    continue
                digest = _sha256(path)
                if existing and existing["size"] == file_stat.st_size and existing["sha256"] == digest:
                    _upsert_file(conn, rel_path, path.suffix.lower(), file_stat.st_size, file_stat.st_mtime, digest, None)
                    stats.skipped += 1
                    continue

                text = extract_text(path, max_chars=settings.max_extract_chars)
                chunks = list(_chunk_text(text, settings.chunk_chars, settings.chunk_overlap))
                file_id = _upsert_file(conn, rel_path, path.suffix.lower(), file_stat.st_size, file_stat.st_mtime, digest, None)
                conn.execute("DELETE FROM chunks WHERE file_id = ?", (file_id,))
                conn.execute("DELETE FROM chunks_fts WHERE path = ?", (rel_path,))
                for idx, chunk in enumerate(chunks):
                    cursor = conn.execute(
                        "INSERT INTO chunks(file_id, chunk_no, content) VALUES (?, ?, ?)",
                        (file_id, idx, chunk),
                    )
                    chunk_id = cursor.lastrowid
                    conn.execute(
                        "INSERT INTO chunks_fts(content, path, chunk_id) VALUES (?, ?, ?)",
                        (_tokenize(chunk), rel_path, chunk_id),
                    )
                stats.indexed += 1
            except Exception as exc:  # noqa: BLE001 - indexers should keep going per file.
                stats.failed += 1
                try:
                    file_stat = path.stat()
                    _upsert_file(conn, rel_path, path.suffix.lower(), file_stat.st_size, file_stat.st_mtime, "", str(exc))
                except OSError:
                    pass
            stats.resume_after = rel_path
        conn.commit()
    if not stats.timed_out:
        stats.resume_after = None
    return stats


def search(query: str, limit: int = 10) -> list[dict]:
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
                """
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
                WHERE f.path = ? OR f.path LIKE ?
                ORDER BY score, f.path, c.chunk_no
                LIMIT ?
                """,
                (clean_query, prefix_like, clean_query, prefix_like, limit),
            ).fetchall()
            if not rows:
                return []
        if not rows and tokens:
            try:
                rows = conn.execute(
                    """
                    SELECT f.path, c.chunk_no, c.content, bm25(chunks_fts) AS score
                    FROM chunks_fts
                    JOIN chunks c ON c.id = chunks_fts.chunk_id
                    JOIN files f ON f.id = c.file_id
                    WHERE chunks_fts MATCH ?
                    ORDER BY score
                    LIMIT ?
                    """,
                    (tokens, limit),
                ).fetchall()
            except sqlite3.OperationalError:
                rows = []
        if not rows:
            rows = conn.execute(
                """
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
                WHERE c.content LIKE ? OR f.path LIKE ?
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


def summary() -> dict:
    with connect() as conn:
        files = conn.execute("SELECT COUNT(*) AS n FROM files").fetchone()["n"]
        chunks = conn.execute("SELECT COUNT(*) AS n FROM chunks").fetchone()["n"]
        failures = conn.execute("SELECT COUNT(*) AS n FROM files WHERE error IS NOT NULL").fetchone()["n"]
        wiki_published = conn.execute("SELECT COUNT(*) AS n FROM wiki_pages WHERE status = 'published'").fetchone()["n"]
        wiki_staged = conn.execute("SELECT COUNT(*) AS n FROM wiki_pages WHERE status = 'staged'").fetchone()["n"]
    return {
        "source_root": str(settings.source_root),
        "wiki_root": str(settings.wiki_root),
        "index_db": str(settings.index_db),
        "files": files,
        "chunks": chunks,
        "failures": failures,
        "wiki_published": wiki_published,
        "wiki_staged": wiki_staged,
    }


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


def _clear_index(conn: sqlite3.Connection, path_prefix: str | None) -> None:
    if not path_prefix:
        conn.execute("DELETE FROM chunks_fts")
        conn.execute("DELETE FROM chunks")
        conn.execute("DELETE FROM files")
        return
    rows = conn.execute(
        "SELECT id, path FROM files WHERE path = ? OR path LIKE ?",
        (path_prefix, f"{path_prefix}/%"),
    ).fetchall()
    for row in rows:
        conn.execute("DELETE FROM chunks_fts WHERE path = ?", (row["path"],))
        conn.execute("DELETE FROM chunks WHERE file_id = ?", (row["id"],))
        conn.execute("DELETE FROM files WHERE id = ?", (row["id"],))


def _resolve_scan_root(path_prefix: str | None) -> tuple[Path, str | None]:
    if not path_prefix:
        return settings.source_root, None
    clean = path_prefix.strip().strip("/")
    if not clean or ".." in Path(clean).parts:
        raise ValueError("invalid path_prefix")
    source_root = settings.source_root.resolve()
    target = (settings.source_root / clean).resolve()
    if source_root not in target.parents and target != source_root:
        raise ValueError("path_prefix outside source root")
    return target, clean


def _normalize_resume_after(start_after: str | None, path_prefix: str | None) -> str | None:
    clean = (start_after or "").strip().strip("/")
    if not clean:
        return None
    if ".." in Path(clean).parts:
        raise ValueError("invalid start_after")
    if path_prefix:
        prefix = f"{path_prefix}/"
        if clean == path_prefix:
            return ""
        if clean.startswith(prefix):
            return clean[len(prefix):]
    return clean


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
