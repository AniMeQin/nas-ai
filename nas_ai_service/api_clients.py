from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from fastapi import HTTPException, Request

from .config import settings
from .control_db import audit_event, connect_control, now_iso
from .management import get_knowledge_base
from .secret_store import SecretStoreUnavailable, delete_secret, get_secret, put_secret


PERMISSION_ORDER = ("search", "query", "graph", "status")
PERMISSIONS = set(PERMISSION_ORDER)
_RATE_EVENTS: dict[int, deque[float]] = defaultdict(deque)
_RATE_LOCK = threading.Lock()


@dataclass(frozen=True)
class AgentContext:
    client_id: int
    client_name: str
    knowledge_base: dict[str, Any]
    permissions: frozenset[str]


def list_api_clients() -> list[dict[str, Any]]:
    with connect_control() as conn:
        clients = conn.execute(
            """
            SELECT c.*,
                   EXISTS(
                     SELECT 1
                     FROM secrets s
                     WHERE s.name = 'api_client:' || c.key_prefix || ':api_key'
                   ) AS key_retrievable
            FROM api_clients c
            ORDER BY c.created_at DESC
            """
        ).fetchall()
        scopes = conn.execute(
            """
            SELECT s.*, k.slug, k.name AS knowledge_base_name
            FROM api_client_scopes s
            JOIN knowledge_bases k ON k.id = s.knowledge_base_id
            ORDER BY k.name
            """
        ).fetchall()
    scopes_by_client: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for row in scopes:
        scopes_by_client[int(row["client_id"])].append(_public_scope(dict(row)))
    return [_public_client(dict(row), scopes_by_client[int(row["id"])]) for row in clients]


def create_api_client(payload: dict[str, Any], created_by: int) -> tuple[dict[str, Any], str]:
    name = str(payload.get("name") or "").strip()
    if not 1 <= len(name) <= 100:
        raise ValueError("API client name is required and must be at most 100 characters")
    expires_at = _normalize_expiry(payload.get("expires_at"))
    rate_limit = _bounded_rate(payload.get("rate_limit_per_minute"))
    scopes = _normalize_scopes(payload.get("scopes"))
    prefix, token, token_hash = _new_token()
    now = now_iso()
    with connect_control() as conn:
        cursor = conn.execute(
            """
            INSERT INTO api_clients(
              name, key_prefix, key_hash, enabled, expires_at, rate_limit_per_minute,
              created_by, created_at, updated_at
            ) VALUES (?, ?, ?, 1, ?, ?, ?, ?, ?)
            """,
            (name, prefix, token_hash, expires_at, rate_limit, created_by, now, now),
        )
        client_id = int(cursor.lastrowid)
        for scope in scopes:
            conn.execute(
                """
                INSERT INTO api_client_scopes(
                  client_id, knowledge_base_id, can_search, can_query, can_graph, can_status
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    client_id,
                    scope["knowledge_base_id"],
                    int("search" in scope["permissions"]),
                    int("query" in scope["permissions"]),
                    int("graph" in scope["permissions"]),
                    int("status" in scope["permissions"]),
                ),
            )
        put_secret(_api_key_secret_name(prefix), token, connection=conn)
        conn.commit()
    audit_event(
        "user",
        created_by,
        "api_client.create",
        target_type="api_client",
        target_id=client_id,
        metadata={"scope_count": len(scopes)},
    )
    return get_api_client(client_id), token


def get_api_client(client_id: int) -> dict[str, Any]:
    clients = [item for item in list_api_clients() if item["id"] == client_id]
    if not clients:
        raise ValueError("API client not found")
    return clients[0]


def get_api_client_key(client_id: int) -> str | None:
    with connect_control() as conn:
        client = conn.execute(
            "SELECT key_prefix, key_hash FROM api_clients WHERE id = ?",
            (client_id,),
        ).fetchone()
    if client is None:
        raise ValueError("API client not found")
    token = get_secret(_api_key_secret_name(client["key_prefix"]))
    if token is None:
        return None
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    if not hmac.compare_digest(token_hash, client["key_hash"]):
        raise SecretStoreUnavailable("stored API key does not match the active API key")
    return token


def rotate_api_client(client_id: int, actor_id: int) -> tuple[dict[str, Any], str]:
    prefix, token, token_hash = _new_token()
    with connect_control() as conn:
        existing = conn.execute(
            "SELECT key_prefix FROM api_clients WHERE id = ?",
            (client_id,),
        ).fetchone()
        if existing is None:
            raise ValueError("API client not found")
        conn.execute(
            """
            UPDATE api_clients
            SET key_prefix = ?, key_hash = ?, enabled = 1, updated_at = ?
            WHERE id = ?
            """,
            (prefix, token_hash, now_iso(), client_id),
        )
        put_secret(_api_key_secret_name(prefix), token, connection=conn)
        delete_secret(
            _api_key_secret_name(existing["key_prefix"]),
            connection=conn,
        )
        conn.commit()
    audit_event("user", actor_id, "api_client.rotate", target_type="api_client", target_id=client_id)
    return get_api_client(client_id), token


def set_api_client_enabled(client_id: int, enabled: bool, actor_id: int) -> dict[str, Any]:
    get_api_client(client_id)
    with connect_control() as conn:
        conn.execute(
            "UPDATE api_clients SET enabled = ?, updated_at = ? WHERE id = ?",
            (int(enabled), now_iso(), client_id),
        )
        conn.commit()
    audit_event(
        "user",
        actor_id,
        "api_client.enable" if enabled else "api_client.revoke",
        target_type="api_client",
        target_id=client_id,
    )
    return get_api_client(client_id)


def authorize_agent(request: Request, slug: str, permission: str) -> AgentContext:
    if permission not in PERMISSIONS:
        raise RuntimeError("unsupported agent permission")
    authorization = request.headers.get("Authorization", "")
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(status_code=401, detail="valid bearer API key required")
    prefix = _token_prefix(token)
    if not prefix:
        raise HTTPException(status_code=401, detail="invalid API key")
    with connect_control() as conn:
        client = conn.execute(
            "SELECT * FROM api_clients WHERE key_prefix = ?",
            (prefix,),
        ).fetchone()
        if client is None or not hmac.compare_digest(
            hashlib.sha256(token.encode("utf-8")).hexdigest(), client["key_hash"]
        ):
            raise HTTPException(status_code=401, detail="invalid API key")
        if not client["enabled"] or _expired(client["expires_at"]):
            raise HTTPException(status_code=401, detail="API key is disabled or expired")
        scope = conn.execute(
            """
            SELECT s.*, k.id AS kb_id, k.slug
            FROM api_client_scopes s
            JOIN knowledge_bases k ON k.id = s.knowledge_base_id
            WHERE s.client_id = ? AND k.slug = ? AND k.enabled = 1
            """,
            (client["id"], slug),
        ).fetchone()
        if scope is None or not scope[f"can_{permission}"]:
            raise HTTPException(status_code=403, detail="API key is not authorized for this knowledge base operation")
        conn.execute(
            "UPDATE api_clients SET last_used_at = ? WHERE id = ?",
            (now_iso(), client["id"]),
        )
        conn.commit()
    _enforce_rate_limit(int(client["id"]), int(client["rate_limit_per_minute"]))
    kb = get_knowledge_base(kb_id=int(scope["kb_id"]))
    permissions = frozenset(
        name for name in PERMISSION_ORDER if bool(scope[f"can_{name}"])
    )
    return AgentContext(
        client_id=int(client["id"]),
        client_name=client["name"],
        knowledge_base=kb,
        permissions=permissions,
    )


def list_authorized_knowledge_bases(request: Request) -> list[dict[str, Any]]:
    authorization = request.headers.get("Authorization", "")
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(status_code=401, detail="valid bearer API key required")
    prefix = _token_prefix(token)
    with connect_control() as conn:
        client = conn.execute("SELECT * FROM api_clients WHERE key_prefix = ?", (prefix,)).fetchone()
        if client is None or not hmac.compare_digest(
            hashlib.sha256(token.encode("utf-8")).hexdigest(), client["key_hash"]
        ):
            raise HTTPException(status_code=401, detail="invalid API key")
        if not client["enabled"] or _expired(client["expires_at"]):
            raise HTTPException(status_code=401, detail="API key is disabled or expired")
        rows = conn.execute(
            """
            SELECT k.id, k.name, k.slug, k.path_prefix, k.retrieval_mode,
                   s.can_search, s.can_query, s.can_graph, s.can_status
            FROM api_client_scopes s
            JOIN knowledge_bases k ON k.id = s.knowledge_base_id
            WHERE s.client_id = ? AND k.enabled = 1
            ORDER BY k.name
            """,
            (client["id"],),
        ).fetchall()
        conn.execute(
            "UPDATE api_clients SET last_used_at = ? WHERE id = ?",
            (now_iso(), client["id"]),
        )
        conn.commit()
    _enforce_rate_limit(int(client["id"]), int(client["rate_limit_per_minute"]))
    return [
        {
            "id": row["id"],
            "name": row["name"],
            "slug": row["slug"],
            "path_prefix": row["path_prefix"],
            "retrieval_mode": row["retrieval_mode"],
            "permissions": [name for name in PERMISSION_ORDER if bool(row[f"can_{name}"])],
        }
        for row in rows
    ]


def _normalize_scopes(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list) or not value:
        raise ValueError("at least one knowledge base scope is required")
    result: list[dict[str, Any]] = []
    seen: set[int] = set()
    for item in value:
        if not isinstance(item, dict):
            raise ValueError("invalid API client scope")
        kb_id = int(item.get("knowledge_base_id") or 0)
        if kb_id in seen:
            raise ValueError("knowledge base scopes must be unique")
        kb = get_knowledge_base(kb_id=kb_id)
        permissions = {str(name) for name in item.get("permissions", [])}
        if not permissions or not permissions <= PERMISSIONS:
            raise ValueError("scope permissions must use search, query, graph, or status")
        seen.add(kb_id)
        result.append({"knowledge_base_id": kb["id"], "permissions": permissions})
    return result


def _new_token() -> tuple[str, str, str]:
    prefix = secrets.token_hex(4)
    token = f"nasai_{prefix}_{secrets.token_urlsafe(32)}"
    return prefix, token, hashlib.sha256(token.encode("utf-8")).hexdigest()


def _token_prefix(token: str) -> str:
    parts = token.split("_", 2)
    return parts[1] if len(parts) == 3 and parts[0] == "nasai" else ""


def _api_key_secret_name(prefix: str) -> str:
    return f"api_client:{prefix}:api_key"


def _normalize_expiry(value: Any) -> str | None:
    if value in {None, ""}:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("expires_at must be an ISO 8601 date and time") from exc
    parsed = parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    if parsed <= datetime.now(UTC):
        raise ValueError("expires_at must be in the future")
    return parsed.astimezone(UTC).isoformat()


def _expired(value: str | None) -> bool:
    if not value:
        return False
    parsed = datetime.fromisoformat(value)
    parsed = parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    return parsed <= datetime.now(UTC)


def _bounded_rate(value: Any) -> int:
    if value in {None, ""}:
        return max(1, settings.api_rate_limit_per_minute)
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("rate_limit_per_minute must be an integer") from exc
    if not 1 <= number <= 6000:
        raise ValueError("rate_limit_per_minute must be between 1 and 6000")
    return number


def _enforce_rate_limit(client_id: int, limit: int) -> None:
    now = time.monotonic()
    with _RATE_LOCK:
        events = _RATE_EVENTS[client_id]
        while events and events[0] <= now - 60:
            events.popleft()
        if len(events) >= max(1, limit):
            raise HTTPException(status_code=429, detail="API rate limit exceeded")
        events.append(now)


def _public_scope(scope: dict[str, Any]) -> dict[str, Any]:
    return {
        "knowledge_base_id": scope["knowledge_base_id"],
        "slug": scope["slug"],
        "knowledge_base_name": scope["knowledge_base_name"],
        "permissions": [name for name in PERMISSION_ORDER if bool(scope[f"can_{name}"])],
    }


def _public_client(client: dict[str, Any], scopes: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "id": client["id"],
        "name": client["name"],
        "key_prefix": client["key_prefix"],
        "enabled": bool(client["enabled"]),
        "expires_at": client["expires_at"],
        "rate_limit_per_minute": client["rate_limit_per_minute"],
        "created_by": client["created_by"],
        "last_used_at": client["last_used_at"],
        "created_at": client["created_at"],
        "updated_at": client["updated_at"],
        "key_retrievable": bool(client.get("key_retrievable")),
        "scopes": scopes,
    }
