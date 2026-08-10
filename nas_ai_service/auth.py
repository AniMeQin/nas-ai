from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import unicodedata
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from fastapi import Header, HTTPException, Request

from .config import settings
from .control_db import audit_event, connect_control, now_iso


SCRYPT_N = 2**14
SCRYPT_R = 8
SCRYPT_P = 1


@dataclass(frozen=True)
class SessionContext:
    user_id: int
    username: str
    role: str
    csrf_token: str
    session_hash: str


def validate_username(username: str) -> tuple[str, str]:
    clean = unicodedata.normalize("NFKC", username).strip()
    if not 3 <= len(clean) <= 64:
        raise ValueError("username must be between 3 and 64 characters")
    if not all(char.isalnum() or char in "_.-@" for char in clean):
        raise ValueError("username contains unsupported characters")
    return clean, clean.casefold()


def validate_password(password: str) -> None:
    if not 12 <= len(password) <= 256:
        raise ValueError("password must be between 12 and 256 characters")
    categories = [
        any(char.islower() for char in password),
        any(char.isupper() for char in password),
        any(char.isdigit() for char in password),
        any(not char.isalnum() for char in password),
    ]
    if sum(categories) < 3:
        raise ValueError("password must use at least three character categories")


def hash_password(password: str) -> str:
    validate_password(password)
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P)
    return "$".join(
        (
            "scrypt",
            str(SCRYPT_N),
            str(SCRYPT_R),
            str(SCRYPT_P),
            base64.urlsafe_b64encode(salt).decode("ascii"),
            base64.urlsafe_b64encode(digest).decode("ascii"),
        )
    )


def verify_password(password: str, encoded: str) -> bool:
    try:
        algorithm, n, r, p, salt_value, digest_value = encoded.split("$", 5)
        if algorithm != "scrypt":
            return False
        salt = base64.urlsafe_b64decode(salt_value)
        expected = base64.urlsafe_b64decode(digest_value)
        actual = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=int(n),
            r=int(r),
            p=int(p),
            dklen=len(expected),
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(actual, expected)


def users_exist() -> bool:
    with connect_control() as conn:
        return conn.execute("SELECT 1 FROM users LIMIT 1").fetchone() is not None


def create_first_admin(username: str, password: str, setup_token: str) -> dict:
    if users_exist():
        raise ValueError("system is already initialized")
    configured_token = settings.setup_token
    if not configured_token:
        raise RuntimeError("NAS_AI_SETUP_TOKEN is not configured")
    if not _constant_time_text_compare(setup_token, configured_token):
        raise PermissionError("invalid setup token")
    display, key = validate_username(username)
    password_hash = hash_password(password)
    now = now_iso()
    with connect_control() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if conn.execute("SELECT 1 FROM users LIMIT 1").fetchone() is not None:
            conn.rollback()
            raise ValueError("system is already initialized")
        try:
            cursor = conn.execute(
                """
                INSERT INTO users(
                  username, username_key, password_hash, role, password_changed_at, created_at, updated_at
                ) VALUES (?, ?, ?, 'admin', ?, ?, ?)
                """,
                (display, key, password_hash, now, now, now),
            )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        user_id = int(cursor.lastrowid)
    audit_event("user", user_id, "auth.setup", target_type="user", target_id=user_id)
    return {"id": user_id, "username": display, "role": "admin"}


def authenticate(
    username: str,
    password: str,
    client_key: str = "unknown",
) -> dict | None:
    try:
        _, key = validate_username(username)
    except ValueError:
        key = unicodedata.normalize("NFKC", username).strip().casefold()
    now = datetime.now(UTC)
    with connect_control() as conn:
        throttle = conn.execute(
            """
            SELECT failed_attempts, blocked_until
            FROM auth_throttles
            WHERE username_key = ? AND client_key = ?
            """,
            (key, client_key),
        ).fetchone()
        if throttle is not None:
            blocked_until = _parse_time(throttle["blocked_until"])
            if blocked_until and blocked_until > now:
                _dummy_password_work(password)
                raise PermissionError("该客户端登录失败次数过多，请稍后再试")
        row = conn.execute("SELECT * FROM users WHERE username_key = ?", (key,)).fetchone()
        if row is None or not row["active"]:
            _dummy_password_work(password)
            _record_login_failure(conn, key, client_key, now)
            conn.commit()
            return None
        if not verify_password(password, row["password_hash"]):
            _record_login_failure(conn, key, client_key, now)
            conn.commit()
            return None
        conn.execute(
            "DELETE FROM auth_throttles WHERE username_key = ? AND client_key = ?",
            (key, client_key),
        )
        conn.execute(
            "UPDATE users SET failed_attempts = 0, locked_until = NULL, updated_at = ? WHERE id = ?",
            (now.isoformat(), row["id"]),
        )
        conn.commit()
        return {"id": row["id"], "username": row["username"], "role": row["role"]}


def _record_login_failure(
    conn,
    username_key: str,
    client_key: str,
    now: datetime,
) -> None:
    row = conn.execute(
        """
        SELECT failed_attempts, blocked_until
        FROM auth_throttles
        WHERE username_key = ? AND client_key = ?
        """,
        (username_key, client_key),
    ).fetchone()
    attempts = int(row["failed_attempts"]) if row else 0
    blocked_until = _parse_time(row["blocked_until"]) if row else None
    if blocked_until and blocked_until <= now:
        attempts = 0
    attempts += 1
    next_block = None
    if attempts >= max(1, settings.login_max_attempts):
        next_block = (
            now + timedelta(seconds=max(10, settings.login_lock_seconds))
        ).isoformat()
        attempts = 0
    conn.execute(
        """
        INSERT INTO auth_throttles(
          username_key, client_key, failed_attempts, blocked_until, updated_at
        ) VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(username_key, client_key) DO UPDATE SET
          failed_attempts = excluded.failed_attempts,
          blocked_until = excluded.blocked_until,
          updated_at = excluded.updated_at
        """,
        (username_key, client_key, attempts, next_block, now.isoformat()),
    )
    conn.execute(
        """
        DELETE FROM auth_throttles
        WHERE updated_at < ?
        """,
        ((now - timedelta(days=7)).isoformat(),),
    )


def create_session(user_id: int) -> tuple[str, str]:
    token = secrets.token_urlsafe(32)
    session_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    csrf_token = secrets.token_urlsafe(24)
    now = datetime.now(UTC)
    expires = now + timedelta(hours=max(1, settings.session_ttl_hours))
    with connect_control() as conn:
        conn.execute("DELETE FROM sessions WHERE expires_at <= ?", (now.isoformat(),))
        conn.execute(
            """
            INSERT INTO sessions(session_hash, user_id, csrf_token, expires_at, last_seen_at, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (session_hash, user_id, csrf_token, expires.isoformat(), now.isoformat(), now.isoformat()),
        )
        conn.commit()
    return token, csrf_token


def destroy_session(token: str | None) -> None:
    if not token:
        return
    session_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    with connect_control() as conn:
        conn.execute("DELETE FROM sessions WHERE session_hash = ?", (session_hash,))
        conn.commit()


def require_session(request: Request) -> SessionContext:
    token = request.cookies.get(settings.session_cookie_name)
    if not token:
        raise HTTPException(status_code=401, detail="login required")
    session_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    now = datetime.now(UTC)
    with connect_control() as conn:
        row = conn.execute(
            """
            SELECT s.session_hash, s.csrf_token, s.expires_at, u.id AS user_id, u.username, u.role, u.active
            FROM sessions s
            JOIN users u ON u.id = s.user_id
            WHERE s.session_hash = ?
            """,
            (session_hash,),
        ).fetchone()
        if row is None or not row["active"] or _parse_time(row["expires_at"]) <= now:
            conn.execute("DELETE FROM sessions WHERE session_hash = ?", (session_hash,))
            conn.commit()
            raise HTTPException(status_code=401, detail="session expired")
        conn.execute(
            "UPDATE sessions SET last_seen_at = ? WHERE session_hash = ?",
            (now.isoformat(), session_hash),
        )
        conn.commit()
    return SessionContext(
        user_id=int(row["user_id"]),
        username=row["username"],
        role=row["role"],
        csrf_token=row["csrf_token"],
        session_hash=row["session_hash"],
    )


def require_csrf(
    request: Request,
    x_csrf_token: str | None = Header(default=None, alias="X-CSRF-Token"),
) -> SessionContext:
    context = require_session(request)
    if not x_csrf_token or not _constant_time_text_compare(x_csrf_token, context.csrf_token):
        raise HTTPException(status_code=403, detail="invalid CSRF token")
    return context


def require_admin(context: SessionContext) -> SessionContext:
    if context.role != "admin":
        raise HTTPException(status_code=403, detail="administrator role required")
    return context


def require_operator(context: SessionContext) -> SessionContext:
    if context.role not in {"admin", "operator"}:
        raise HTTPException(status_code=403, detail="operator role required")
    return context


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    parsed = datetime.fromisoformat(value)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _dummy_password_work(password: str) -> None:
    hashlib.scrypt(
        password.encode("utf-8"),
        salt=b"nas-ai-login-dummy",
        n=SCRYPT_N,
        r=SCRYPT_R,
        p=SCRYPT_P,
    )


def _constant_time_text_compare(left: str, right: str) -> bool:
    return hmac.compare_digest(left.encode("utf-8"), right.encode("utf-8"))
