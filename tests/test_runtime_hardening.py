from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from nas_ai_service import config
from nas_ai_service.auth import authenticate, create_first_admin
from nas_ai_service.auto_sync import AutoSyncService
from nas_ai_service.config import settings
from nas_ai_service.control_db import connect_control


def test_login_throttle_is_scoped_to_account_and_client(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "control_db", tmp_path / "control.sqlite")
    create_first_admin(
        "admin",
        "AdminPassword!2026",
        "test-setup-token",
    )

    for _ in range(settings.login_max_attempts):
        assert authenticate("admin", "wrong-password", "attacker-client") is None
    with pytest.raises(PermissionError):
        authenticate("admin", "AdminPassword!2026", "attacker-client")

    user = authenticate("admin", "AdminPassword!2026", "trusted-client")
    assert user is not None
    assert user["username"] == "admin"


def test_auto_sync_cursor_state_survives_service_restart(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state_path = tmp_path / "auto-sync-state.json"
    monkeypatch.setattr(settings, "auto_sync_state_path", state_path)
    first = AutoSyncService()
    first._root_cursor = 3
    first._scan_cursors = {"large-root": "large-root/part-0042.txt"}
    first._persist_state()

    restored = AutoSyncService()

    assert restored._root_cursor == 3
    assert restored._scan_cursors == {
        "large-root": "large-root/part-0042.txt"
    }
    assert state_path.stat().st_mode & 0o777 == 0o600


def test_invalid_integer_environment_has_clear_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NAS_AI_MAX_FILE_MB", "not-a-number")

    with pytest.raises(ValueError, match="NAS_AI_MAX_FILE_MB must be an integer"):
        config.Settings()


def test_control_database_migrates_auth_throttle_and_remote_read_mode() -> None:
    with connect_control() as connection:
        table = connection.execute(
            """
            SELECT name FROM sqlite_master
            WHERE type = 'table' AND name = 'auth_throttles'
            """
        ).fetchone()
        version = connection.execute(
            "SELECT MAX(version) AS version FROM schema_migrations"
        ).fetchone()["version"]
        source_columns = {
            row["name"] for row in connection.execute("PRAGMA table_info(sources)").fetchall()
        }

    assert table is not None
    assert "remote_read_mode" in source_columns
    assert version == 5


def test_existing_remote_sources_keep_mirror_mode_during_v5_migration(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    control_db = tmp_path / "control-v4.sqlite"
    connection = sqlite3.connect(control_db)
    connection.executescript(
        """
        CREATE TABLE schema_migrations (
          version INTEGER PRIMARY KEY,
          applied_at TEXT NOT NULL
        );
        INSERT INTO schema_migrations(version, applied_at)
        VALUES (4, '2026-01-01T00:00:00+00:00');
        CREATE TABLE sources (
          id INTEGER PRIMARY KEY,
          source_type TEXT NOT NULL
        );
        INSERT INTO sources(id, source_type) VALUES (7, 'webdav');
        """
    )
    connection.close()
    monkeypatch.setattr(settings, "control_db", control_db)

    with connect_control() as migrated:
        source = migrated.execute(
            "SELECT remote_read_mode FROM sources WHERE id = 7"
        ).fetchone()
        version = migrated.execute(
            "SELECT MAX(version) AS version FROM schema_migrations"
        ).fetchone()["version"]

    assert source["remote_read_mode"] == "mirror"
    assert version == 5
