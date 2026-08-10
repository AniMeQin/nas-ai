from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import tempfile
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import urlsplit, urlunsplit

from .config import settings
from .control_db import connect_control, now_iso
from .secret_store import get_secret


REMOTE_SOURCE_TYPES = frozenset({"smb", "webdav", "sftp"})
REMOTE_READ_MODES = frozenset({"mount", "mirror"})
logger = logging.getLogger(__name__)


def runtime_root(source: dict[str, Any]) -> Path:
    if source["source_type"] == "local_mount":
        return Path(source["root_path"])
    if remote_read_mode(source) == "mount":
        return Path(source["root_path"])
    cache_path = str(source.get("cache_path") or "").strip()
    if not cache_path:
        cache_path = str(settings.source_cache_root / str(source["id"]))
    return Path(cache_path)


def index_prefix(source: dict[str, Any], path_prefix: str | None = None) -> str:
    namespace = str(source.get("path_namespace") or "").strip().strip("/")
    clean_path = str(path_prefix or "").strip().strip("/")
    return "/".join(item for item in (namespace, clean_path) if item)


def strip_index_prefix(source: dict[str, Any], value: str | None) -> str | None:
    if value is None:
        return None
    namespace = str(source.get("path_namespace") or "").strip().strip("/")
    if not namespace:
        return value
    if value == namespace:
        return ""
    marker = f"{namespace}/"
    return value[len(marker) :] if value.startswith(marker) else value


def rclone_available() -> bool:
    return _rclone_executable() is not None


def remote_read_mode(source: dict[str, Any]) -> str:
    """Keep pre-migration records and direct callers on the legacy mirror behavior."""
    mode = str(source.get("remote_read_mode") or "mirror").strip().lower()
    if mode not in REMOTE_READ_MODES:
        raise ValueError("remote_read_mode must be mount or mirror")
    return mode


def test_remote_source(source: dict[str, Any]) -> dict[str, Any]:
    started = now_iso()
    command = ["lsjson", _remote_spec(source), "--max-depth", "1"]
    completed = _run_rclone(source, command, timeout=60)
    try:
        entries = json.loads(completed.stdout or "[]")
    except json.JSONDecodeError:
        entries = []
    return {
        "ok": True,
        "checked_at": started,
        "items_visible": len(entries) if isinstance(entries, list) else 0,
        "rclone": True,
    }


def list_remote_directories(
    source: dict[str, Any],
    relative_path: str = "",
    *,
    limit: int = 200,
    offset: int = 0,
) -> dict[str, Any]:
    clean_path = _clean_relative_path(relative_path)
    command = [
        "lsjson",
        _remote_spec(source, clean_path),
        "--dirs-only",
        "--max-depth",
        "1",
    ]
    completed = _run_rclone(source, command, timeout=60)
    try:
        entries = json.loads(completed.stdout or "[]")
    except json.JSONDecodeError as exc:
        raise RuntimeError("remote directory listing returned invalid data") from exc
    if not isinstance(entries, list):
        raise RuntimeError("remote directory listing returned an unexpected response")
    excluded = source.get("exclude_dirs") or []
    if isinstance(excluded, str):
        excluded = excluded.split(",")
    excluded_names = {str(item).strip() for item in excluded if str(item).strip()}
    items = []
    for entry in entries:
        if not isinstance(entry, dict) or not entry.get("IsDir"):
            continue
        name = str(entry.get("Name") or entry.get("Path") or "").strip()
        if (
            not name
            or name.startswith(".")
            or name in excluded_names
            or any(character in name for character in ("\x00", "\n", "\r", "/", "\\"))
            or name in {".", ".."}
        ):
            continue
        item_path = "/".join(part for part in (clean_path, name) if part)
        items.append({"name": name, "path": item_path, "is_directory": True})
    items.sort(key=lambda item: item["name"].casefold())
    page_size = max(1, min(limit, 500))
    page_offset = max(0, offset)
    page_items = items[page_offset : page_offset + page_size]
    next_offset = page_offset + len(page_items)
    return {
        "source_id": source["id"],
        "path": clean_path,
        "items": page_items,
        "total": len(items),
        "has_more": next_offset < len(items),
        "next_offset": next_offset if next_offset < len(items) else None,
    }


def validate_remote_directory(source: dict[str, Any], relative_path: str) -> str:
    clean_path = _clean_relative_path(relative_path)
    if not clean_path:
        raise ValueError("knowledge base path_prefix is required and must be relative")
    completed = _run_rclone(
        source,
        ["lsjson", _remote_spec(source, clean_path), "--stat"],
        timeout=60,
    )
    try:
        entry = json.loads(completed.stdout or "{}")
    except json.JSONDecodeError as exc:
        raise RuntimeError("remote directory check returned invalid data") from exc
    if not isinstance(entry, dict) or not entry.get("IsDir"):
        raise ValueError("knowledge base directory does not exist")
    return clean_path


def refresh_remote_source(
    source: dict[str, Any],
    path_prefix: str | None = None,
) -> dict[str, Any]:
    clean_path = _clean_relative_path(path_prefix or "")
    if source["source_type"] not in REMOTE_SOURCE_TYPES:
        return {
            "refreshed": False,
            "source_type": source["source_type"],
            "root_path": str(runtime_root(source)),
            "path_prefix": clean_path,
        }
    if remote_read_mode(source) != "mirror":
        raise RuntimeError("mount-mode remote sources must be prepared as a read-only mount")
    cache_root, allowed_root = _remote_local_root(source)
    cache_root.mkdir(parents=True, exist_ok=True)
    sync_root = (cache_root / clean_path).resolve(strict=False) if clean_path else cache_root
    if sync_root != cache_root and cache_root not in sync_root.parents:
        raise ValueError("remote source sync path must stay inside its cache root")
    sync_root.mkdir(parents=True, exist_ok=True)
    trash_root = allowed_root / ".trash" / str(source["id"]) / datetime.now(UTC).strftime(
        "%Y%m%dT%H%M%SZ"
    )
    if clean_path:
        trash_root /= clean_path
    command = [
        "sync",
        _remote_spec(source, clean_path),
        str(sync_root),
        "--create-empty-src-dirs",
        "--delete-after",
        "--backup-dir",
        str(trash_root),
        "--retries",
        "2",
        "--low-level-retries",
        "3",
        "--contimeout",
        "15s",
        "--timeout",
        "5m",
    ]
    completed = _run_rclone(source, command, timeout=3600)
    object_count = sum(1 for path in cache_root.rglob("*") if path.is_file())
    synced_at = now_iso()
    with connect_control() as conn:
        conn.execute(
            """
            UPDATE sources
            SET last_status = 'ok', last_error = NULL, last_checked_at = ?,
                last_synced_at = ?, last_object_count = ?, updated_at = ?
            WHERE id = ?
            """,
            (synced_at, synced_at, object_count, synced_at, source["id"]),
        )
        conn.commit()
    return {
        "refreshed": True,
        "source_type": source["source_type"],
        "remote_read_mode": "mirror",
        "root_path": str(cache_root),
        "path_prefix": clean_path,
        "object_count": object_count,
        "synced_at": synced_at,
        "downloaded_to_cache": True,
        "message": _last_output_line(completed.stderr),
    }


@contextmanager
def prepare_remote_source(
    source: dict[str, Any],
    path_prefix: str | None = None,
) -> Iterator[dict[str, Any]]:
    """Make one source scope readable for the duration of an indexing job."""
    clean_path = _clean_relative_path(path_prefix or "")
    if source["source_type"] not in REMOTE_SOURCE_TYPES:
        yield {
            "refreshed": False,
            "source_type": source["source_type"],
            "remote_read_mode": "local",
            "root_path": str(runtime_root(source)),
            "path_prefix": clean_path,
            "downloaded_to_cache": False,
        }
        return
    try:
        if remote_read_mode(source) == "mirror":
            yield refresh_remote_source(source, clean_path)
            return
        with _mount_remote_source(source, clean_path) as result:
            yield result
    except (OSError, RuntimeError, ValueError) as exc:
        _record_remote_source_error(source, exc)
        raise


@contextmanager
def _mount_remote_source(
    source: dict[str, Any],
    clean_path: str,
) -> Iterator[dict[str, Any]]:
    mount_root = runtime_root(source).resolve()
    if not mount_root.exists() or not mount_root.is_dir():
        raise RuntimeError("configured read-only mount path does not exist or is not a directory")
    if not os.access(mount_root, os.R_OK | os.X_OK):
        raise RuntimeError("configured read-only mount path is not readable")
    if source.get("read_only_required", True) and os.access(mount_root, os.W_OK):
        raise RuntimeError(
            "configured remote mount path is writable; mount WebDAV read-only "
            "or explicitly disable the read-only requirement"
        )
    scan_root = (
        (mount_root / clean_path).resolve() if clean_path else mount_root
    )
    if scan_root != mount_root and mount_root not in scan_root.parents:
        raise ValueError("remote source mount path escapes its configured root")
    if not scan_root.exists() or not scan_root.is_dir():
        raise RuntimeError("knowledge base directory is not visible in the read-only mount")
    checked_at = now_iso()
    with connect_control() as conn:
        conn.execute(
            """
            UPDATE sources
            SET last_status = 'ok', last_error = NULL, last_checked_at = ?, updated_at = ?
            WHERE id = ?
            """,
            (checked_at, checked_at, source["id"]),
        )
        conn.commit()
    yield {
        "refreshed": False,
        "mounted": True,
        "source_type": source["source_type"],
        "remote_read_mode": "mount",
        "root_path": str(mount_root),
        "path_prefix": clean_path,
        "checked_at": checked_at,
        "downloaded_to_cache": False,
    }


def _remote_local_root(source: dict[str, Any]) -> tuple[Path, Path]:
    local_root = runtime_root(source).resolve(strict=False)
    allowed_root = settings.source_cache_root.resolve(strict=False)
    if allowed_root != local_root and allowed_root not in local_root.parents:
        raise ValueError("remote source local path must stay inside NAS_AI_SOURCE_CACHE_ROOT")
    return local_root, allowed_root


def _record_remote_source_error(source: dict[str, Any], exc: Exception) -> None:
    checked_at = now_iso()
    try:
        with connect_control() as conn:
            conn.execute(
                """
                UPDATE sources
                SET last_status = 'error', last_error = ?, last_checked_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (str(exc)[:1000], checked_at, checked_at, source["id"]),
            )
            conn.commit()
    except Exception:
        logger.exception("remote source failure status could not be persisted")


def _run_rclone(
    source: dict[str, Any],
    command: list[str],
    *,
    timeout: int,
) -> subprocess.CompletedProcess[str]:
    with _rclone_arguments(source, command) as arguments:
        try:
            completed = subprocess.run(
                arguments,
                check=False,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError("remote source operation timed out") from exc
    if completed.returncode != 0:
        detail = _last_output_line(completed.stderr) or "rclone operation failed"
        raise RuntimeError(detail[:1000])
    return completed


@contextmanager
def _rclone_arguments(
    source: dict[str, Any],
    command: list[str],
) -> Iterator[list[str]]:
    executable = _rclone_executable()
    if not executable:
        raise RuntimeError(
            "configured rclone executable was not found or is not executable"
        )
    password = ""
    if source.get("secret_name"):
        password = get_secret(str(source["secret_name"])) or ""
    obscured = _obscure_password(executable, password) if password else ""
    config_text = _rclone_config(source, obscured)
    config_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            prefix="nas-ai-rclone-",
            suffix=".conf",
            delete=False,
        ) as handle:
            config_path = Path(handle.name)
            os.chmod(config_path, 0o600)
            handle.write(config_text)
        arguments = [executable, "--config", str(config_path), *command]
        if source["source_type"] == "webdav" and not source.get("verify_tls", True):
            arguments.append("--no-check-certificate")
        yield arguments
    finally:
        if config_path is not None:
            config_path.unlink(missing_ok=True)


def _rclone_executable() -> str | None:
    configured = str(settings.rclone_binary or "").strip()
    if not configured:
        return None
    if Path(configured).is_absolute() or "/" in configured:
        path = Path(configured).expanduser()
        return str(path) if path.is_file() and os.access(path, os.X_OK) else None
    return shutil.which(configured)


def _obscure_password(executable: str, password: str) -> str:
    try:
        completed = subprocess.run(
            [executable, "obscure", "-"],
            input=f"{password}\n",
            check=False,
            capture_output=True,
            text=True,
            timeout=10,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("rclone password preparation timed out") from exc
    if completed.returncode != 0 or not completed.stdout.strip():
        raise RuntimeError("rclone could not prepare the remote credential")
    return completed.stdout.strip().splitlines()[-1]


def _rclone_config(source: dict[str, Any], obscured_password: str) -> str:
    source_type = source["source_type"]
    endpoint = _safe_config_value(source.get("endpoint"), "endpoint")
    username = _safe_optional_config_value(source.get("username"), "username")
    if source_type in {"smb", "sftp"} and not username:
        raise ValueError(f"remote source username is required for {source_type.upper()}")
    domain = ""
    if source_type == "smb" and "\\" in username:
        candidate_domain, candidate_username = username.split("\\", 1)
        if candidate_domain and candidate_username:
            domain = candidate_domain
            username = candidate_username
    port = source.get("port")
    rows = ["[nasai]", f"type = {source_type}"]
    if source_type == "webdav":
        rows.extend([f"url = {_webdav_url(endpoint, port)}", "vendor = other"])
    else:
        rows.append(f"host = {endpoint}")
    if port and source_type != "webdav":
        rows.append(f"port = {int(port)}")
    if username:
        rows.append(f"user = {username}")
    if domain:
        rows.append(f"domain = {domain}")
    if obscured_password:
        rows.append(f"pass = {obscured_password}")
    return "\n".join(rows) + "\n"


def _webdav_url(endpoint: str, port: int | None) -> str:
    if not port:
        return endpoint
    parsed = urlsplit(endpoint)
    if parsed.port is not None:
        return endpoint
    return urlunsplit(parsed._replace(netloc=f"{parsed.netloc}:{int(port)}"))


def _remote_spec(source: dict[str, Any], relative_path: str = "") -> str:
    remote_path = str(source.get("remote_path") or "").strip()
    if "\x00" in remote_path or "\n" in remote_path or "\r" in remote_path:
        raise ValueError("invalid remote path")
    normalized_remote_path = remote_path.replace("\\", "/")
    if ".." in Path(normalized_remote_path).parts:
        raise ValueError("remote path must not contain parent traversal")
    if source["source_type"] == "smb":
        normalized_remote_path = normalized_remote_path.strip("/")
        if not normalized_remote_path:
            raise ValueError("SMB remote path must include a share name")
    clean_path = _clean_relative_path(relative_path)
    if clean_path:
        normalized_remote_path = f"{normalized_remote_path.rstrip('/')}/{clean_path}"
    return f"nasai:{normalized_remote_path}"


def _clean_relative_path(value: str) -> str:
    raw = str(value or "").strip().replace("\\", "/")
    clean = raw.strip("/")
    if any(character in clean for character in ("\x00", "\n", "\r")):
        raise ValueError("invalid directory path")
    if clean and (".." in Path(clean).parts or Path(clean).is_absolute()):
        raise ValueError("invalid directory path")
    return clean


def _safe_config_value(value: Any, name: str) -> str:
    text = str(value or "").strip()
    if not text or any(character in text for character in ("\x00", "\n", "\r")):
        raise ValueError(f"remote source {name} is required and must be one line")
    return text


def _safe_optional_config_value(value: Any, name: str) -> str:
    text = str(value or "").strip()
    if any(character in text for character in ("\x00", "\n", "\r")):
        raise ValueError(f"remote source {name} must be one line")
    return text


def _last_output_line(value: str) -> str:
    lines = [line.strip() for line in (value or "").splitlines() if line.strip()]
    return lines[-1] if lines else ""
