from __future__ import annotations

import logging
import os
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .config import settings
from .control_db import connect_control, now_iso, row_dict
from .remote_sources import (
    REMOTE_SOURCE_TYPES,
    list_remote_directories,
    prepare_remote_source,
    runtime_root,
    test_remote_source,
    validate_remote_directory,
)
from .secret_store import delete_secret, get_secret, put_secret, secret_store_ready


SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,62}$")
logger = logging.getLogger(__name__)


def list_sources() -> list[dict[str, Any]]:
    with connect_control() as conn:
        rows = conn.execute("SELECT * FROM sources ORDER BY enabled DESC, name, id").fetchall()
    return [_public_source(dict(row)) for row in rows]


def get_source() -> dict[str, Any] | None:
    """Return the first source for compatibility with the original single-source API."""
    with connect_control() as conn:
        row = conn.execute("SELECT * FROM sources ORDER BY enabled DESC, id LIMIT 1").fetchone()
    return _public_source(row_dict(row))


def create_source(payload: dict[str, Any]) -> dict[str, Any]:
    return _save_source_record(payload, source_id=None, update_first=False)


def save_source(payload: dict[str, Any], source_id: int | None = None) -> dict[str, Any]:
    """Save a source, retaining the old update-first behavior when no id is supplied."""
    return _save_source_record(payload, source_id=source_id, update_first=source_id is None)


def _save_source_record(
    payload: dict[str, Any],
    *,
    source_id: int | None,
    update_first: bool,
) -> dict[str, Any]:
    name = str(payload.get("name") or "").strip()
    if not 1 <= len(name) <= 100:
        raise ValueError("source name is required and must be at most 100 characters")
    source_type = str(payload.get("source_type") or "local_mount").strip().lower()
    if source_type not in {"local_mount", *REMOTE_SOURCE_TYPES}:
        raise ValueError("source_type must be local_mount, smb, webdav, or sftp")
    requested_remote_read_mode = payload.get("remote_read_mode")
    if requested_remote_read_mode is None and (source_id is not None or update_first):
        with connect_control() as conn:
            if source_id is not None:
                mode_row = conn.execute(
                    "SELECT remote_read_mode FROM sources WHERE id = ?",
                    (source_id,),
                ).fetchone()
            else:
                mode_row = conn.execute(
                    "SELECT remote_read_mode FROM sources ORDER BY id LIMIT 1"
                ).fetchone()
        if mode_row is not None:
            requested_remote_read_mode = mode_row["remote_read_mode"]
    remote_read_mode = str(requested_remote_read_mode or "mirror").strip().lower()
    if remote_read_mode not in {"mount", "mirror"}:
        raise ValueError("remote_read_mode must be mount or mirror")
    endpoint = str(payload.get("endpoint") or "").strip()
    remote_path = str(payload.get("remote_path") or "").strip()
    username = str(payload.get("username") or "").strip()
    port = _optional_port(payload.get("port"))
    verify_tls = bool(payload.get("verify_tls", True))
    sync_interval_seconds = _bounded_int(
        payload.get("sync_interval_seconds", 300), 60, 3600, "sync_interval_seconds"
    )
    if source_type == "local_mount":
        remote_read_mode = "mount"
        normalized_root = _absolute_path(payload.get("root_path"), "source root path")
        cache_path = ""
        endpoint = ""
        remote_path = ""
        username = ""
        port = None
    else:
        _validate_remote_location(source_type, endpoint, remote_path)
        if any(character in username for character in ("\x00", "\n", "\r")):
            raise ValueError("remote username must be one line")
        if source_type in {"smb", "sftp"} and not username:
            raise ValueError(f"{source_type.upper()} username is required")
        requested_cache = str(payload.get("cache_path") or "").strip()
        normalized_cache = (
            _absolute_path(requested_cache, "cache path") if requested_cache else None
        )
        if normalized_cache:
            allowed_cache_root = settings.source_cache_root.resolve(strict=False)
            if (
                normalized_cache != allowed_cache_root
                and allowed_cache_root not in normalized_cache.parents
            ):
                raise ValueError("cache path must stay inside NAS_AI_SOURCE_CACHE_ROOT")
        normalized_root = (
            _absolute_path(payload.get("root_path"), "read-only mount path")
            if remote_read_mode == "mount"
            else normalized_cache or Path("")
        )
        cache_path = str(normalized_cache) if normalized_cache else ""
    exclude_dirs = _csv(payload.get("exclude_dirs"), settings.exclude_dirs)
    exclude_keywords = _csv(payload.get("exclude_keywords"), settings.exclude_keywords)
    max_file_mb = _bounded_int(payload.get("max_file_mb"), 1, 2048, "max_file_mb")
    max_extract_chars = _bounded_int(
        payload.get("max_extract_chars"), 1000, 5_000_000, "max_extract_chars"
    )
    enabled = bool(payload.get("enabled", True))
    read_only_required = bool(payload.get("read_only_required", True))
    credential = str(payload.get("credential") or "")
    if credential and not secret_store_ready():
        raise RuntimeError("NAS_AI_MASTER_KEY is not configured or invalid")
    now = now_iso()
    secret_to_delete: str | None = None
    with connect_control() as conn:
        if source_id is None and update_first:
            row = conn.execute("SELECT id FROM sources ORDER BY id LIMIT 1").fetchone()
            source_id = int(row["id"]) if row else None
        existing = None
        if source_id is not None:
            existing = conn.execute(
                """
                SELECT secret_name, path_namespace, root_path, cache_path
                FROM sources WHERE id = ?
                """,
                (source_id,),
            ).fetchone()
            if existing is None:
                raise ValueError("source not found")
        if existing:
            secret_name = existing["secret_name"]
            path_namespace = existing["path_namespace"]
            if source_type == "local_mount":
                secret_to_delete = secret_name
                secret_name = None
            else:
                if remote_read_mode == "mirror" and not cache_path:
                    cache_path = str(
                        Path(existing["cache_path"] or settings.source_cache_root / str(source_id)).resolve(
                            strict=False
                        )
                    )
                    normalized_root = Path(cache_path)
                elif remote_read_mode == "mount" and not cache_path:
                    cache_path = str(existing["cache_path"] or "")
                if not secret_name:
                    secret_name = f"source:{source_id}:credential"
            conn.execute(
                """
                UPDATE sources SET
                  name = ?, source_type = ?, root_path = ?, enabled = ?, read_only_required = ?,
                  exclude_dirs = ?, exclude_keywords = ?, max_file_mb = ?, max_extract_chars = ?,
                  endpoint = ?, port = ?, remote_path = ?, username = ?, secret_name = ?,
                  cache_path = ?, path_namespace = ?, sync_interval_seconds = ?, verify_tls = ?,
                  remote_read_mode = ?,
                  last_status = NULL, last_error = NULL, updated_at = ?
                WHERE id = ?
                """,
                (
                    name,
                    source_type,
                    str(normalized_root),
                    int(enabled),
                    int(read_only_required),
                    exclude_dirs,
                    exclude_keywords,
                    max_file_mb,
                    max_extract_chars,
                    endpoint,
                    port,
                    remote_path,
                    username,
                    secret_name,
                    cache_path,
                    path_namespace,
                    sync_interval_seconds,
                    int(verify_tls),
                    remote_read_mode,
                    now,
                    source_id,
                ),
            )
        else:
            cursor = conn.execute(
                """
                INSERT INTO sources(
                  name, source_type, root_path, enabled, read_only_required,
                  exclude_dirs, exclude_keywords, max_file_mb, max_extract_chars,
                  endpoint, port, remote_path, username, cache_path,
                  sync_interval_seconds, verify_tls, remote_read_mode, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    name,
                    source_type,
                    str(normalized_root),
                    int(enabled),
                    int(read_only_required),
                    exclude_dirs,
                    exclude_keywords,
                    max_file_mb,
                    max_extract_chars,
                    endpoint,
                    port,
                    remote_path,
                    username,
                    cache_path,
                    sync_interval_seconds,
                    int(verify_tls),
                    remote_read_mode,
                    now,
                    now,
                ),
            )
            source_id = int(cursor.lastrowid)
            source_count = int(conn.execute("SELECT COUNT(*) AS n FROM sources").fetchone()["n"])
            path_namespace = "" if source_count == 1 else f"@source-{source_id}"
            secret_name = (
                f"source:{source_id}:credential" if source_type != "local_mount" else None
            )
            if (
                source_type != "local_mount"
                and remote_read_mode == "mirror"
                and not cache_path
            ):
                cache_path = str((settings.source_cache_root / str(source_id)).resolve(strict=False))
                normalized_root = Path(cache_path)
            conn.execute(
                """
                UPDATE sources
                SET root_path = ?, cache_path = ?, path_namespace = ?, secret_name = ?
                WHERE id = ?
                """,
                (str(normalized_root), cache_path, path_namespace, secret_name, source_id),
            )
        conn.commit()
    if credential and secret_name:
        put_secret(secret_name, credential)
    if secret_to_delete:
        delete_secret(secret_to_delete)
    return get_source_by_id(source_id)


def delete_source(source_id: int) -> None:
    with connect_control() as conn:
        source = conn.execute(
            "SELECT secret_name FROM sources WHERE id = ?", (source_id,)
        ).fetchone()
        if source is None:
            raise ValueError("source not found")
        conn.execute("DELETE FROM sources WHERE id = ?", (source_id,))
        conn.commit()
    if source["secret_name"]:
        delete_secret(source["secret_name"])


def get_source_by_id(source_id: int) -> dict[str, Any]:
    return _public_source(get_source_record(source_id))


def get_source_record(source_id: int) -> dict[str, Any]:
    with connect_control() as conn:
        row = conn.execute("SELECT * FROM sources WHERE id = ?", (source_id,)).fetchone()
    if row is None:
        raise ValueError("source not found")
    return dict(row)


def test_source(source_id: int | None = None) -> dict[str, Any]:
    if source_id:
        source = get_source_record(source_id)
    else:
        public_source = get_source()
        source = get_source_record(public_source["id"]) if public_source else None
    if source is None:
        raise ValueError("source is not configured")
    checked_at = now_iso()
    if source["source_type"] in REMOTE_SOURCE_TYPES:
        error = None
        try:
            check = test_remote_source(source)
            if source.get("remote_read_mode") == "mount":
                with prepare_remote_source(source) as mounted:
                    check["read_path"] = mounted
            ok = True
        except (RuntimeError, ValueError) as exc:
            check = {"checked_at": checked_at, "rclone": False}
            error = str(exc)
            ok = False
            logger.warning(
                "remote source test failed: source_id=%s source_type=%s error=%s",
                source["id"],
                source["source_type"],
                error,
            )
        with connect_control() as conn:
            conn.execute(
                "UPDATE sources SET last_status = ?, last_error = ?, last_checked_at = ? WHERE id = ?",
                ("ok" if ok else "error", error, checked_at, source["id"]),
            )
            conn.commit()
        return {
            "ok": ok,
            "source": get_source_by_id(source["id"]),
            "check": check,
            "error": error,
        }
    root = runtime_root(source)
    result: dict[str, Any] = {
        "exists": False,
        "is_directory": False,
        "readable": False,
        "writable": False,
        "top_level_directories": 0,
        "checked_at": checked_at,
    }
    error = None
    try:
        result["exists"] = root.exists()
        result["is_directory"] = root.is_dir()
        result["readable"] = os.access(root, os.R_OK) if result["exists"] else False
        result["writable"] = os.access(root, os.W_OK) if result["exists"] else False
        if result["is_directory"] and result["readable"]:
            result["top_level_directories"] = sum(
                1 for item in root.iterdir() if item.is_dir() and not item.name.startswith(".")
            )
    except OSError as exc:
        error = str(exc)
    ok = bool(result["exists"] and result["is_directory"] and result["readable"])
    if source["read_only_required"] and result["writable"]:
        result["warning"] = "source is writable while read-only enforcement is enabled"
        error = "source must be mounted read-only or the requirement must be explicitly disabled"
        ok = False
    with connect_control() as conn:
        conn.execute(
            "UPDATE sources SET last_status = ?, last_error = ?, last_checked_at = ? WHERE id = ?",
            ("ok" if ok else "error", error, checked_at, source["id"]),
        )
        conn.commit()
    return {"ok": ok, "source": get_source_by_id(source["id"]), "check": result, "error": error}


def source_tree(
    relative_path: str = "",
    limit: int = 200,
    offset: int = 0,
    source_id: int | None = None,
) -> dict[str, Any]:
    source = get_source_by_id(source_id) if source_id else get_source()
    if source is None:
        raise ValueError("source is not configured")
    if source["source_type"] in REMOTE_SOURCE_TYPES:
        return list_remote_directories(
            get_source_record(source["id"]),
            relative_path,
            limit=limit,
            offset=offset,
        )
    root = runtime_root(source).resolve()
    clean = relative_path.strip().strip("/")
    if clean and ".." in Path(clean).parts:
        raise ValueError("invalid directory path")
    target = (root / clean).resolve()
    if root not in target.parents and target != root:
        raise ValueError("directory is outside source root")
    if not target.exists() or not target.is_dir():
        raise ValueError("directory not found")
    excluded = set(source["exclude_dirs"])
    items = []
    for child in sorted(target.iterdir(), key=lambda item: item.name.casefold()):
        if child.name.startswith(".") or child.name in excluded:
            continue
        try:
            resolved = child.resolve()
            if root not in resolved.parents and resolved != root:
                continue
            is_directory = child.is_dir()
        except OSError:
            continue
        if not is_directory:
            continue
        items.append(
            {
                "name": child.name,
                "path": child.relative_to(root).as_posix(),
                "is_directory": True,
            }
        )
    page_size = max(1, min(limit, 500))
    page_offset = max(0, offset)
    page_items = items[page_offset : page_offset + page_size]
    next_offset = page_offset + len(page_items)
    return {
        "source_id": source["id"],
        "path": clean,
        "items": page_items,
        "total": len(items),
        "has_more": next_offset < len(items),
        "next_offset": next_offset if next_offset < len(items) else None,
    }


def list_llm_profiles() -> list[dict[str, Any]]:
    with connect_control() as conn:
        rows = conn.execute(
            """
            SELECT p.*, EXISTS(SELECT 1 FROM secrets s WHERE s.name = p.secret_name) AS has_api_key
            FROM llm_profiles p ORDER BY p.name
            """
        ).fetchall()
    return [_public_llm(dict(row)) for row in rows]


def get_llm_profile(profile_id: int, include_secret: bool = False) -> dict[str, Any]:
    with connect_control() as conn:
        row = conn.execute(
            """
            SELECT p.*, EXISTS(SELECT 1 FROM secrets s WHERE s.name = p.secret_name) AS has_api_key
            FROM llm_profiles p WHERE p.id = ?
            """,
            (profile_id,),
        ).fetchone()
    if row is None:
        raise ValueError("LLM profile not found")
    record = dict(row)
    result = _public_llm(record)
    if include_secret and record.get("secret_name"):
        result["api_key"] = get_secret(record["secret_name"])
    return result


def save_llm_profile(payload: dict[str, Any], profile_id: int | None = None) -> dict[str, Any]:
    name = str(payload.get("name") or "").strip()
    if not 1 <= len(name) <= 100:
        raise ValueError("profile name is required and must be at most 100 characters")
    api_mode = str(payload.get("api_mode") or "disabled").strip().lower()
    if api_mode not in {"disabled", "chat_completions", "anthropic_messages"}:
        raise ValueError("unsupported api_mode")
    auth_mode = str(payload.get("auth_mode") or "api_key").strip().lower()
    if auth_mode not in {"api_key", "bearer_token", "none"}:
        raise ValueError("auth_mode must be api_key, bearer_token, or none")
    if api_mode == "disabled":
        auth_mode = "none"
    base_url = str(payload.get("base_url") or "").strip().rstrip("/")
    model = str(payload.get("model") or "").strip()
    if api_mode != "disabled" and (not base_url or not model):
        raise ValueError("base_url and model are required for an enabled LLM profile")
    if base_url and not base_url.startswith(("https://", "http://")):
        raise ValueError("base_url must use http or https")
    lowered_base_url = base_url.lower()
    if api_mode == "chat_completions" and (
        "/anthropic" in lowered_base_url or lowered_base_url.endswith("/messages")
    ):
        raise ValueError(
            "接口地址是 Anthropic 兼容入口，请将接口类型改为 Anthropic Messages。"
        )
    if api_mode == "anthropic_messages" and lowered_base_url.endswith("/chat/completions"):
        raise ValueError(
            "接口地址是 Chat Completions，请将接口类型改为 OpenAI 兼容。"
        )
    if "minimax" in lowered_base_url and model and not model.lower().startswith("minimax-"):
        raise ValueError(
            "MiniMax 模型 ID 需要填写完整名称，例如 MiniMax-M3，不能只填 M3。"
        )
    timeout_seconds = _bounded_int(payload.get("timeout_seconds", 60), 1, 600, "timeout_seconds")
    max_input_chars = _bounded_int(
        payload.get("max_input_chars", settings.compile_max_chars),
        100,
        500_000,
        "max_input_chars",
    )
    enabled = bool(payload.get("enabled", True))
    api_key = str(payload.get("api_key") or "")
    if api_key and not secret_store_ready():
        raise RuntimeError("NAS_AI_MASTER_KEY is not configured or invalid")
    has_existing_secret = False
    if profile_id is not None:
        with connect_control() as conn:
            row = conn.execute(
                """
                SELECT EXISTS(
                  SELECT 1 FROM secrets s WHERE s.name = p.secret_name
                ) AS has_secret
                FROM llm_profiles p WHERE p.id = ?
                """,
                (profile_id,),
            ).fetchone()
        if row is None:
            raise ValueError("LLM profile not found")
        has_existing_secret = bool(row["has_secret"])
    if api_mode != "disabled" and auth_mode != "none" and not (api_key or has_existing_secret):
        raise ValueError("a credential is required for the selected authentication mode")
    now = now_iso()
    with connect_control() as conn:
        try:
            if profile_id is None:
                cursor = conn.execute(
                    """
                    INSERT INTO llm_profiles(
                      name, api_mode, auth_mode, base_url, model, timeout_seconds,
                      max_input_chars, enabled, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        name,
                        api_mode,
                        auth_mode,
                        base_url,
                        model,
                        timeout_seconds,
                        max_input_chars,
                        int(enabled),
                        now,
                        now,
                    ),
                )
                profile_id = int(cursor.lastrowid)
                secret_name = f"llm_profile:{profile_id}:api_key"
                conn.execute("UPDATE llm_profiles SET secret_name = ? WHERE id = ?", (secret_name, profile_id))
            else:
                existing = conn.execute(
                    "SELECT secret_name FROM llm_profiles WHERE id = ?", (profile_id,)
                ).fetchone()
                if existing is None:
                    raise ValueError("LLM profile not found")
                secret_name = existing["secret_name"] or f"llm_profile:{profile_id}:api_key"
                conn.execute(
                    """
                    UPDATE llm_profiles SET
                      name = ?, api_mode = ?, auth_mode = ?, base_url = ?, model = ?, secret_name = ?,
                      timeout_seconds = ?, max_input_chars = ?, enabled = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        name,
                        api_mode,
                        auth_mode,
                        base_url,
                        model,
                        secret_name,
                        timeout_seconds,
                        max_input_chars,
                        int(enabled),
                        now,
                        profile_id,
                    ),
                )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
    if api_key:
        put_secret(secret_name, api_key)
    return get_llm_profile(profile_id)


def delete_llm_profile(profile_id: int) -> None:
    with connect_control() as conn:
        row = conn.execute("SELECT secret_name FROM llm_profiles WHERE id = ?", (profile_id,)).fetchone()
        if row is None:
            raise ValueError("LLM profile not found")
        conn.execute("DELETE FROM llm_profiles WHERE id = ?", (profile_id,))
        conn.commit()
    if row["secret_name"]:
        delete_secret(row["secret_name"])


def list_knowledge_bases() -> list[dict[str, Any]]:
    with connect_control() as conn:
        rows = conn.execute(
            """
            SELECT k.*, s.name AS source_name, s.enabled AS source_enabled,
                   s.source_type, s.root_path AS source_root, s.path_namespace,
                   p.name AS llm_profile_name
            FROM knowledge_bases k
            JOIN sources s ON s.id = k.source_id
            LEFT JOIN llm_profiles p ON p.id = k.llm_profile_id
            ORDER BY k.name
            """
        ).fetchall()
    return [_public_kb(dict(row)) for row in rows]


def get_knowledge_base(kb_id: int | None = None, slug: str | None = None) -> dict[str, Any]:
    if kb_id is None and not slug:
        raise ValueError("knowledge base id or slug is required")
    clause = "k.id = ?" if kb_id is not None else "k.slug = ?"
    value: Any = kb_id if kb_id is not None else slug
    with connect_control() as conn:
        row = conn.execute(
            f"""
            SELECT k.*, s.name AS source_name, s.root_path AS source_root,
                   s.enabled AS source_enabled, s.source_type, s.path_namespace,
                   p.name AS llm_profile_name
            FROM knowledge_bases k
            JOIN sources s ON s.id = k.source_id
            LEFT JOIN llm_profiles p ON p.id = k.llm_profile_id
            WHERE {clause}
            """,
            (value,),
        ).fetchone()
    if row is None:
        raise ValueError("knowledge base not found")
    return _public_kb(dict(row))


def save_knowledge_base(payload: dict[str, Any], kb_id: int | None = None) -> dict[str, Any]:
    name = str(payload.get("name") or "").strip()
    slug = str(payload.get("slug") or "").strip().lower()
    if not 1 <= len(name) <= 100:
        raise ValueError("knowledge base name is required and must be at most 100 characters")
    if not SLUG_RE.fullmatch(slug):
        raise ValueError("slug must use 2-63 lowercase letters, numbers, or hyphens")
    source_id = int(payload.get("source_id") or 0)
    source = get_source_record(source_id)
    requested_prefix = str(payload.get("path_prefix") or "")
    if source["source_type"] in REMOTE_SOURCE_TYPES:
        clean_prefix = validate_remote_directory(source, requested_prefix)
    else:
        clean_prefix = _validate_prefix(Path(source["root_path"]), requested_prefix)
    llm_profile_id = payload.get("llm_profile_id")
    if llm_profile_id in {"", 0, "0"}:
        llm_profile_id = None
    if llm_profile_id is not None:
        get_llm_profile(int(llm_profile_id))
        llm_profile_id = int(llm_profile_id)
    retrieval_mode = str(payload.get("retrieval_mode") or "wiki_first")
    if retrieval_mode not in {"wiki_first", "raw", "wiki"}:
        raise ValueError("unsupported retrieval_mode")
    published_only = bool(payload.get("published_only", True))
    enabled = bool(payload.get("enabled", True))
    auto_sync = bool(payload.get("auto_sync", False))
    now = now_iso()
    with connect_control() as conn:
        try:
            if kb_id is None:
                cursor = conn.execute(
                    """
                    INSERT INTO knowledge_bases(
                      name, slug, source_id, path_prefix, llm_profile_id, retrieval_mode,
                      published_only, enabled, auto_sync, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        name,
                        slug,
                        source_id,
                        clean_prefix,
                        llm_profile_id,
                        retrieval_mode,
                        int(published_only),
                        int(enabled),
                        int(auto_sync),
                        now,
                        now,
                    ),
                )
                kb_id = int(cursor.lastrowid)
            else:
                if conn.execute("SELECT 1 FROM knowledge_bases WHERE id = ?", (kb_id,)).fetchone() is None:
                    raise ValueError("knowledge base not found")
                conn.execute(
                    """
                    UPDATE knowledge_bases SET
                      name = ?, slug = ?, source_id = ?, path_prefix = ?, llm_profile_id = ?,
                      retrieval_mode = ?, published_only = ?, enabled = ?, auto_sync = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        name,
                        slug,
                        source_id,
                        clean_prefix,
                        llm_profile_id,
                        retrieval_mode,
                        int(published_only),
                        int(enabled),
                        int(auto_sync),
                        now,
                        kb_id,
                    ),
                )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
    return get_knowledge_base(kb_id=kb_id)


def delete_knowledge_base(kb_id: int) -> None:
    get_knowledge_base(kb_id=kb_id)
    with connect_control() as conn:
        conn.execute("DELETE FROM knowledge_bases WHERE id = ?", (kb_id,))
        conn.commit()


def _public_source(source: dict[str, Any] | None) -> dict[str, Any] | None:
    if source is None:
        return None
    result = dict(source)
    result["has_credential"] = bool(result.get("secret_name"))
    result.pop("secret_name", None)
    for key in ("enabled", "read_only_required", "verify_tls"):
        result[key] = bool(result[key])
    result["exclude_dirs"] = [item for item in result.get("exclude_dirs", "").split(",") if item]
    result["exclude_keywords"] = [item for item in result.get("exclude_keywords", "").split(",") if item]
    return result


def _public_llm(profile: dict[str, Any]) -> dict[str, Any]:
    result = dict(profile)
    result.pop("secret_name", None)
    result["enabled"] = bool(result["enabled"])
    result["has_api_key"] = bool(result.get("has_api_key"))
    result["has_credential"] = result["has_api_key"]
    return result


def _public_kb(kb: dict[str, Any]) -> dict[str, Any]:
    result = dict(kb)
    for key in ("published_only", "enabled", "auto_sync", "source_enabled"):
        if key not in result:
            continue
        result[key] = bool(result[key])
    return result


def _csv(value: Any, default: set[str] | tuple[str, ...]) -> str:
    items = value if isinstance(value, list) else str(value or "").split(",")
    clean = []
    for item in items:
        text = str(item).strip()
        if text and text not in clean:
            clean.append(text)
    if not clean and value is None:
        clean = sorted(default) if isinstance(default, set) else list(default)
    return ",".join(clean)


def _bounded_int(value: Any, minimum: int, maximum: int, name: str) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be an integer") from exc
    if not minimum <= number <= maximum:
        raise ValueError(f"{name} must be between {minimum} and {maximum}")
    return number


def _optional_port(value: Any) -> int | None:
    if value in {None, "", 0, "0"}:
        return None
    return _bounded_int(value, 1, 65535, "port")


def _absolute_path(value: Any, name: str) -> Path:
    raw = str(value or "").strip()
    if not raw or "\x00" in raw:
        raise ValueError(f"{name} is required")
    path = Path(raw).expanduser()
    if not path.is_absolute():
        raise ValueError(f"{name} must be absolute")
    return path.resolve(strict=False)


def _validate_remote_location(source_type: str, endpoint: str, remote_path: str) -> None:
    if not endpoint or any(character in endpoint for character in ("\x00", "\n", "\r")):
        raise ValueError("remote endpoint is required and must be one line")
    clean_remote_path = remote_path.replace("\\", "/")
    if "\x00" in clean_remote_path or ".." in Path(clean_remote_path).parts:
        raise ValueError("remote path must not contain parent traversal")
    if source_type == "webdav":
        parsed = urlparse(endpoint)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError("WebDAV endpoint must be a valid http or https URL")
    else:
        if "://" in endpoint or "/" in endpoint or "\\" in endpoint:
            raise ValueError("SMB and SFTP endpoints must be host names or IP addresses")
    if source_type == "smb" and not clean_remote_path.strip("/"):
        raise ValueError("SMB remote path must include a share name")


def _validate_prefix(root: Path, prefix: str) -> str:
    clean = prefix.strip().strip("/")
    if not clean or ".." in Path(clean).parts:
        raise ValueError("knowledge base path_prefix is required and must be relative")
    resolved_root = root.resolve()
    target = (resolved_root / clean).resolve()
    if resolved_root not in target.parents:
        raise ValueError("knowledge base path is outside source root")
    if not target.exists() or not target.is_dir():
        raise ValueError("knowledge base directory does not exist")
    return target.relative_to(resolved_root).as_posix()
