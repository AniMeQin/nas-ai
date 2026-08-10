from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from fastapi import HTTPException

from nas_ai_service.admin_api import read_client_key
from nas_ai_service.api_clients import (
    create_api_client,
    get_api_client_key,
    list_api_clients,
    rotate_api_client,
    set_api_client_enabled,
)
from nas_ai_service.auth import SessionContext, create_first_admin
from nas_ai_service.config import settings
from nas_ai_service.control_db import connect_control, now_iso
from nas_ai_service.management import create_source, save_knowledge_base


def test_api_keys_are_encrypted_retrievable_and_admin_only(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    control_db = tmp_path / "control.sqlite"
    source_root = tmp_path / "source"
    (source_root / "team-a").mkdir(parents=True)
    monkeypatch.setattr(settings, "control_db", control_db)
    monkeypatch.setattr(settings, "source_root", source_root)

    admin = create_first_admin(
        "admin",
        "AdminPassword!2026",
        "test-setup-token",
    )
    source = create_source(
        {
            "name": "Test source",
            "source_type": "local_mount",
            "root_path": str(source_root),
            "read_only_required": False,
            "max_file_mb": 80,
            "max_extract_chars": 120000,
        }
    )
    knowledge_base = save_knowledge_base(
        {
            "name": "Team A",
            "slug": "team-a",
            "source_id": source["id"],
            "path_prefix": "team-a",
            "retrieval_mode": "raw",
            "published_only": True,
            "enabled": True,
            "auto_sync": False,
        }
    )
    api_client, api_key = create_api_client(
        {
            "name": "Scoped Agent",
            "rate_limit_per_minute": 60,
            "scopes": [
                {
                    "knowledge_base_id": knowledge_base["id"],
                    "permissions": ["search", "query", "status"],
                }
            ],
        },
        admin["id"],
    )

    assert get_api_client_key(api_client["id"]) == api_key
    assert list_api_clients()[0]["key_retrievable"] is True
    with connect_control() as connection:
        row = connection.execute(
            """
            SELECT c.key_hash, s.ciphertext
            FROM api_clients c
            JOIN secrets s
              ON s.name = 'api_client:' || c.key_prefix || ':api_key'
            WHERE c.id = ?
            """,
            (api_client["id"],),
        ).fetchone()
    assert row["key_hash"] == hashlib.sha256(api_key.encode("utf-8")).hexdigest()
    assert api_key not in row["ciphertext"]

    viewer_context = SessionContext(
        user_id=admin["id"],
        username="admin",
        role="viewer",
        csrf_token="viewer-csrf",
        session_hash="viewer-session",
    )
    with pytest.raises(HTTPException) as forbidden:
        read_client_key(api_client["id"], viewer_context)
    assert forbidden.value.status_code == 403

    admin_context = SessionContext(
        user_id=admin["id"],
        username="admin",
        role="admin",
        csrf_token="admin-csrf",
        session_hash="admin-session",
    )
    revealed = read_client_key(api_client["id"], admin_context)
    assert revealed == {"ok": True, "available": True, "api_key": api_key}

    disabled = set_api_client_enabled(api_client["id"], False, admin["id"])
    assert disabled["enabled"] is False
    assert get_api_client_key(api_client["id"]) == api_key

    rotated_client, rotated_key = rotate_api_client(api_client["id"], admin["id"])
    assert rotated_key != api_key
    assert get_api_client_key(rotated_client["id"]) == rotated_key
    with connect_control() as connection:
        secret_rows = connection.execute(
            "SELECT name, ciphertext FROM secrets WHERE name LIKE 'api_client:%:api_key'"
        ).fetchall()
    assert len(secret_rows) == 1
    assert rotated_key not in secret_rows[0]["ciphertext"]


def test_historical_api_key_without_encrypted_copy_stays_compatible(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "control_db", tmp_path / "control.sqlite")
    admin = create_first_admin(
        "admin",
        "AdminPassword!2026",
        "test-setup-token",
    )
    now = now_iso()
    with connect_control() as connection:
        cursor = connection.execute(
            """
            INSERT INTO api_clients(
              name, key_prefix, key_hash, enabled, expires_at,
              rate_limit_per_minute, created_by, created_at, updated_at
            ) VALUES (?, ?, ?, 1, NULL, 60, ?, ?, ?)
            """,
            ("Historical Agent", "deadbeef", "0" * 64, admin["id"], now, now),
        )
        connection.commit()
        client_id = int(cursor.lastrowid)

    assert list_api_clients()[0]["key_retrievable"] is False
    assert get_api_client_key(client_id) is None
    admin_context = SessionContext(
        user_id=admin["id"],
        username="admin",
        role="admin",
        csrf_token="admin-csrf",
        session_hash="admin-session",
    )
    revealed = read_client_key(client_id, admin_context)
    assert revealed["available"] is False
    assert revealed["api_key"] is None
