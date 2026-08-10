from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .config import settings


CONTROL_SCHEMA_VERSION = 5


class ClosingConnection(sqlite3.Connection):
    """Commit or roll back like sqlite3.Connection, then release the file handle."""

    def __exit__(self, exc_type, exc_value, traceback) -> bool:
        try:
            return super().__exit__(exc_type, exc_value, traceback)
        finally:
            self.close()


SCHEMA_V1 = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS schema_migrations (
  version INTEGER PRIMARY KEY,
  applied_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY,
  username TEXT NOT NULL,
  username_key TEXT NOT NULL UNIQUE,
  password_hash TEXT NOT NULL,
  role TEXT NOT NULL CHECK(role IN ('admin', 'operator', 'viewer')),
  active INTEGER NOT NULL DEFAULT 1,
  failed_attempts INTEGER NOT NULL DEFAULT 0,
  locked_until TEXT,
  password_changed_at TEXT NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
  id INTEGER PRIMARY KEY,
  session_hash TEXT NOT NULL UNIQUE,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  csrf_token TEXT NOT NULL,
  expires_at TEXT NOT NULL,
  last_seen_at TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id);
CREATE INDEX IF NOT EXISTS idx_sessions_expiry ON sessions(expires_at);

CREATE TABLE IF NOT EXISTS secrets (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL UNIQUE,
  nonce TEXT NOT NULL,
  ciphertext TEXT NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sources (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL,
  source_type TEXT NOT NULL DEFAULT 'local_mount' CHECK(source_type IN ('local_mount')),
  root_path TEXT NOT NULL,
  enabled INTEGER NOT NULL DEFAULT 1,
  read_only_required INTEGER NOT NULL DEFAULT 1,
  exclude_dirs TEXT NOT NULL DEFAULT '',
  exclude_keywords TEXT NOT NULL DEFAULT '',
  max_file_mb INTEGER NOT NULL DEFAULT 80,
  max_extract_chars INTEGER NOT NULL DEFAULT 120000,
  last_status TEXT,
  last_error TEXT,
  last_checked_at TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS llm_profiles (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL UNIQUE,
  api_mode TEXT NOT NULL CHECK(api_mode IN ('disabled', 'chat_completions', 'anthropic_messages')),
  base_url TEXT NOT NULL DEFAULT '',
  model TEXT NOT NULL DEFAULT '',
  secret_name TEXT,
  timeout_seconds INTEGER NOT NULL DEFAULT 60,
  max_input_chars INTEGER NOT NULL DEFAULT 9000,
  enabled INTEGER NOT NULL DEFAULT 1,
  last_status TEXT,
  last_error TEXT,
  last_tested_at TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS knowledge_bases (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL,
  slug TEXT NOT NULL UNIQUE,
  source_id INTEGER NOT NULL REFERENCES sources(id) ON DELETE RESTRICT,
  path_prefix TEXT NOT NULL,
  llm_profile_id INTEGER REFERENCES llm_profiles(id) ON DELETE SET NULL,
  retrieval_mode TEXT NOT NULL DEFAULT 'wiki_first' CHECK(retrieval_mode IN ('wiki_first', 'raw', 'wiki')),
  published_only INTEGER NOT NULL DEFAULT 1,
  enabled INTEGER NOT NULL DEFAULT 1,
  auto_sync INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_kb_source ON knowledge_bases(source_id);

CREATE TABLE IF NOT EXISTS api_clients (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL,
  key_prefix TEXT NOT NULL UNIQUE,
  key_hash TEXT NOT NULL,
  enabled INTEGER NOT NULL DEFAULT 1,
  expires_at TEXT,
  rate_limit_per_minute INTEGER NOT NULL DEFAULT 60,
  created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
  last_used_at TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS api_client_scopes (
  client_id INTEGER NOT NULL REFERENCES api_clients(id) ON DELETE CASCADE,
  knowledge_base_id INTEGER NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,
  can_search INTEGER NOT NULL DEFAULT 1,
  can_query INTEGER NOT NULL DEFAULT 1,
  can_graph INTEGER NOT NULL DEFAULT 0,
  can_status INTEGER NOT NULL DEFAULT 1,
  PRIMARY KEY(client_id, knowledge_base_id)
);

CREATE TABLE IF NOT EXISTS sync_jobs (
  id INTEGER PRIMARY KEY,
  knowledge_base_id INTEGER REFERENCES knowledge_bases(id) ON DELETE SET NULL,
  requested_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
  mode TEXT NOT NULL,
  status TEXT NOT NULL,
  progress_json TEXT NOT NULL DEFAULT '{}',
  error TEXT,
  started_at TEXT,
  finished_at TEXT,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sync_jobs_created ON sync_jobs(created_at DESC);

CREATE TABLE IF NOT EXISTS audit_events (
  id INTEGER PRIMARY KEY,
  actor_type TEXT NOT NULL,
  actor_id TEXT,
  action TEXT NOT NULL,
  target_type TEXT,
  target_id TEXT,
  result TEXT NOT NULL,
  metadata_json TEXT NOT NULL DEFAULT '{}',
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audit_created ON audit_events(created_at DESC);
"""


SCHEMA_V2 = """
CREATE TABLE sources_v2 (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL,
  source_type TEXT NOT NULL DEFAULT 'local_mount'
    CHECK(source_type IN ('local_mount', 'smb', 'webdav', 'sftp')),
  root_path TEXT NOT NULL,
  endpoint TEXT NOT NULL DEFAULT '',
  port INTEGER,
  remote_path TEXT NOT NULL DEFAULT '',
  username TEXT NOT NULL DEFAULT '',
  secret_name TEXT,
  cache_path TEXT NOT NULL DEFAULT '',
  path_namespace TEXT NOT NULL DEFAULT '',
  sync_interval_seconds INTEGER NOT NULL DEFAULT 300,
  verify_tls INTEGER NOT NULL DEFAULT 1,
  enabled INTEGER NOT NULL DEFAULT 1,
  read_only_required INTEGER NOT NULL DEFAULT 1,
  exclude_dirs TEXT NOT NULL DEFAULT '',
  exclude_keywords TEXT NOT NULL DEFAULT '',
  max_file_mb INTEGER NOT NULL DEFAULT 80,
  max_extract_chars INTEGER NOT NULL DEFAULT 120000,
  last_status TEXT,
  last_error TEXT,
  last_checked_at TEXT,
  last_synced_at TEXT,
  last_object_count INTEGER,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

INSERT INTO sources_v2(
  id, name, source_type, root_path, enabled, read_only_required,
  exclude_dirs, exclude_keywords, max_file_mb, max_extract_chars,
  last_status, last_error, last_checked_at, created_at, updated_at
)
SELECT
  id, name, source_type, root_path, enabled, read_only_required,
  exclude_dirs, exclude_keywords, max_file_mb, max_extract_chars,
  last_status, last_error, last_checked_at, created_at, updated_at
FROM sources;

DROP TABLE sources;
ALTER TABLE sources_v2 RENAME TO sources;
CREATE INDEX IF NOT EXISTS idx_sources_enabled ON sources(enabled, id);
"""


SCHEMA_V3 = """
ALTER TABLE llm_profiles
ADD COLUMN auth_mode TEXT NOT NULL DEFAULT 'api_key'
CHECK(auth_mode IN ('api_key', 'bearer_token', 'none'));
"""

SCHEMA_V4 = """
CREATE TABLE IF NOT EXISTS auth_throttles (
  username_key TEXT NOT NULL,
  client_key TEXT NOT NULL,
  failed_attempts INTEGER NOT NULL DEFAULT 0,
  blocked_until TEXT,
  updated_at TEXT NOT NULL,
  PRIMARY KEY(username_key, client_key)
);
CREATE INDEX IF NOT EXISTS idx_auth_throttles_updated
ON auth_throttles(updated_at);
"""

SCHEMA_V5 = """
ALTER TABLE sources
ADD COLUMN remote_read_mode TEXT NOT NULL DEFAULT 'mirror'
CHECK(remote_read_mode IN ('mount', 'mirror'));
"""


def now_iso() -> str:
    return datetime.now(UTC).isoformat()


def connect_control() -> sqlite3.Connection:
    path = Path(settings.control_db)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30, factory=ClosingConnection)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    _migrate(conn)
    return conn


def _migrate(conn: sqlite3.Connection) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
    )
    current = conn.execute("SELECT COALESCE(MAX(version), 0) AS version FROM schema_migrations").fetchone()["version"]
    if current < 1:
        conn.executescript(SCHEMA_V1)
        conn.execute(
            "INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (?, ?)",
            (1, now_iso()),
        )
        conn.commit()
        current = 1
    if current < 2:
        conn.commit()
        conn.execute("PRAGMA foreign_keys=OFF")
        try:
            conn.executescript(SCHEMA_V2)
            conn.execute(
                "INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                (2, now_iso()),
            )
            conn.commit()
        finally:
            conn.execute("PRAGMA foreign_keys=ON")
        violations = conn.execute("PRAGMA foreign_key_check").fetchall()
        if violations:
            raise RuntimeError("control database migration created invalid foreign keys")
        current = 2
    if current < 3:
        conn.executescript(SCHEMA_V3)
        conn.execute(
            "INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (?, ?)",
            (3, now_iso()),
        )
        conn.commit()
        current = 3
    if current < 4:
        conn.executescript(SCHEMA_V4)
        conn.execute(
            "INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (?, ?)",
            (4, now_iso()),
        )
        conn.execute(
            "UPDATE users SET failed_attempts = 0, locked_until = NULL"
        )
        conn.commit()
        current = 4
    if current < 5:
        conn.executescript(SCHEMA_V5)
        conn.execute(
            "INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (?, ?)",
            (5, now_iso()),
        )
        conn.commit()
        current = 5
    if current > CONTROL_SCHEMA_VERSION:
        raise RuntimeError(
            f"control database schema {current} is newer than supported {CONTROL_SCHEMA_VERSION}"
        )


def row_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(row) if row is not None else None


def audit_event(
    actor_type: str,
    actor_id: str | int | None,
    action: str,
    *,
    target_type: str | None = None,
    target_id: str | int | None = None,
    result: str = "success",
    metadata: dict[str, Any] | None = None,
) -> None:
    safe_metadata = _redact_metadata(metadata or {})
    with connect_control() as conn:
        conn.execute(
            """
            INSERT INTO audit_events(
              actor_type, actor_id, action, target_type, target_id, result, metadata_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                actor_type,
                str(actor_id) if actor_id is not None else None,
                action,
                target_type,
                str(target_id) if target_id is not None else None,
                result,
                json.dumps(safe_metadata, ensure_ascii=False, sort_keys=True),
                now_iso(),
            ),
        )
        conn.commit()


def _redact_metadata(value: dict[str, Any]) -> dict[str, Any]:
    redacted: dict[str, Any] = {}
    sensitive = {"password", "token", "api_key", "authorization", "secret", "master_key"}
    for key, item in value.items():
        if key.lower() in sensitive or any(part in key.lower() for part in ("password", "token", "secret", "key")):
            redacted[key] = "<redacted>"
        elif isinstance(item, dict):
            redacted[key] = _redact_metadata(item)
        elif isinstance(item, (str, int, float, bool)) or item is None:
            redacted[key] = item
        else:
            redacted[key] = str(item)
    return redacted
