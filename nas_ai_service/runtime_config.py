from __future__ import annotations

from pathlib import Path
from typing import Any

from .config import settings
from .control_db import connect_control, row_dict
from .remote_sources import runtime_root


def active_source() -> dict[str, Any] | None:
    source = configured_source()
    return source if source and source.get("enabled") else None


def configured_source() -> dict[str, Any] | None:
    with connect_control() as conn:
        row = conn.execute(
            "SELECT * FROM sources ORDER BY id LIMIT 1"
        ).fetchone()
    return row_dict(row)


def configured_source_by_id(source_id: int) -> dict[str, Any]:
    with connect_control() as conn:
        row = conn.execute("SELECT * FROM sources WHERE id = ?", (source_id,)).fetchone()
    if row is None:
        raise ValueError("source not found")
    return dict(row)


def effective_source_root() -> Path:
    source = configured_source()
    if source and source.get("root_path"):
        return Path(source["root_path"])
    return settings.source_root


def source_root_for(source: dict[str, Any]) -> Path:
    return runtime_root(source)


def effective_source_limits() -> tuple[int, int, set[str], tuple[str, ...]]:
    source = configured_source()
    if not source:
        return (
            settings.max_file_mb,
            settings.max_extract_chars,
            settings.exclude_dirs,
            settings.exclude_keywords,
        )
    exclude_dirs = {item.strip() for item in source["exclude_dirs"].split(",") if item.strip()}
    exclude_keywords = tuple(
        item.strip().lower() for item in source["exclude_keywords"].split(",") if item.strip()
    )
    return (
        int(source["max_file_mb"]),
        int(source["max_extract_chars"]),
        exclude_dirs,
        exclude_keywords,
    )


def source_limits_for(source: dict[str, Any]) -> tuple[int, int, set[str], tuple[str, ...]]:
    exclude_dirs = {
        item.strip() for item in str(source.get("exclude_dirs") or "").split(",") if item.strip()
    }
    exclude_keywords = tuple(
        item.strip().lower()
        for item in str(source.get("exclude_keywords") or "").split(",")
        if item.strip()
    )
    return (
        int(source.get("max_file_mb") or settings.max_file_mb),
        int(source.get("max_extract_chars") or settings.max_extract_chars),
        exclude_dirs,
        exclude_keywords,
    )
