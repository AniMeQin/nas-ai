from __future__ import annotations

import base64
import binascii
import os
import sqlite3

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .config import settings
from .control_db import connect_control, now_iso


class SecretStoreUnavailable(RuntimeError):
    pass


def secret_store_ready() -> bool:
    try:
        _master_key()
        return True
    except SecretStoreUnavailable:
        return False


def put_secret(
    name: str,
    value: str,
    *,
    connection: sqlite3.Connection | None = None,
) -> None:
    clean_name = name.strip()
    if not clean_name:
        raise ValueError("secret name is required")
    if not value:
        raise ValueError("secret value is required")
    nonce = os.urandom(12)
    ciphertext = AESGCM(_master_key()).encrypt(nonce, value.encode("utf-8"), clean_name.encode("utf-8"))
    now = now_iso()
    values = (
        clean_name,
        base64.urlsafe_b64encode(nonce).decode("ascii"),
        base64.urlsafe_b64encode(ciphertext).decode("ascii"),
        now,
        now,
    )
    if connection is not None:
        _upsert_secret(connection, values)
        return
    with connect_control() as conn:
        _upsert_secret(conn, values)
        conn.commit()


def get_secret(name: str) -> str | None:
    clean_name = name.strip()
    with connect_control() as conn:
        row = conn.execute("SELECT nonce, ciphertext FROM secrets WHERE name = ?", (clean_name,)).fetchone()
    if row is None:
        return None
    try:
        nonce = base64.urlsafe_b64decode(row["nonce"])
        ciphertext = base64.urlsafe_b64decode(row["ciphertext"])
        plaintext = AESGCM(_master_key()).decrypt(nonce, ciphertext, clean_name.encode("utf-8"))
    except Exception as exc:  # cryptography deliberately keeps decryption errors opaque.
        raise SecretStoreUnavailable("stored secret cannot be decrypted with the configured master key") from exc
    return plaintext.decode("utf-8")


def delete_secret(
    name: str,
    *,
    connection: sqlite3.Connection | None = None,
) -> None:
    clean_name = name.strip()
    if connection is not None:
        connection.execute("DELETE FROM secrets WHERE name = ?", (clean_name,))
        return
    with connect_control() as conn:
        conn.execute("DELETE FROM secrets WHERE name = ?", (clean_name,))
        conn.commit()


def _upsert_secret(
    connection: sqlite3.Connection,
    values: tuple[str, str, str, str, str],
) -> None:
    connection.execute(
        """
        INSERT INTO secrets(name, nonce, ciphertext, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(name) DO UPDATE SET
          nonce = excluded.nonce,
          ciphertext = excluded.ciphertext,
          updated_at = excluded.updated_at
        """,
        values,
    )


def _master_key() -> bytes:
    raw = settings.master_key.strip()
    if not raw:
        raise SecretStoreUnavailable("NAS_AI_MASTER_KEY is not configured")
    try:
        key = base64.urlsafe_b64decode(raw.encode("ascii"))
    except (ValueError, binascii.Error, UnicodeEncodeError) as exc:
        raise SecretStoreUnavailable("NAS_AI_MASTER_KEY must be urlsafe base64") from exc
    if len(key) != 32:
        raise SecretStoreUnavailable("NAS_AI_MASTER_KEY must decode to exactly 32 bytes")
    return key
