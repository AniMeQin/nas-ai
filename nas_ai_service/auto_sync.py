from __future__ import annotations

import json
import os
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .config import settings
from .indexer import reindex
from .runtime_config import configured_source, effective_source_limits, effective_source_root
from .wiki import compile_pending_wiki, coverage_summary


class AutoSyncService:
    def __init__(self) -> None:
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._run_thread: threading.Thread | None = None
        self._root_cursor = 0
        self._scan_cursors: dict[str, str] = {}
        self._state_error: str | None = None
        self._load_state()
        self._status: dict[str, Any] = {
            "enabled": settings.auto_sync_enabled,
            "running": False,
            "last_started_at": None,
            "last_finished_at": None,
            "last_error": None,
            "current_root": None,
            "last_result": None,
            "state_error": self._state_error,
        }

    def start(self) -> None:
        if not settings.auto_sync_enabled:
            return
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="nas-ai-auto-sync", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def status(self) -> dict[str, Any]:
        with self._lock:
            data = dict(self._status)
        data["coverage"] = coverage_summary()
        data["settings"] = {
            "interval_seconds": settings.auto_sync_interval_seconds,
            "batch_size": settings.auto_sync_batch_size,
            "max_batches_per_root": settings.auto_sync_max_batches_per_root,
            "reindex_max_seconds": settings.auto_sync_reindex_max_seconds,
            "roots": settings.auto_sync_roots,
            "state_path": str(settings.auto_sync_state_path),
        }
        data["scan_cursors"] = dict(self._scan_cursors)
        return data

    def trigger(self, full: bool = False) -> dict[str, Any]:
        with self._lock:
            if self._status["running"]:
                return {"ok": False, "message": "auto sync is already running", **dict(self._status)}
        self._run_thread = threading.Thread(
            target=self._run_once_guarded,
            kwargs={"full": full},
            name="nas-ai-auto-sync-manual",
            daemon=True,
        )
        self._run_thread.start()
        return {"ok": True, "message": "auto sync started", "full": full}

    def _loop(self) -> None:
        while not self._stop.is_set():
            self._run_once_guarded(full=False)
            self._stop.wait(max(10, settings.auto_sync_interval_seconds))

    def _run_once_guarded(self, full: bool = False) -> None:
        with self._lock:
            if self._status["running"]:
                return
            self._status.update(
                {
                    "running": True,
                    "last_started_at": _now(),
                    "last_error": None,
                    "current_root": None,
                }
            )
        result: dict[str, Any] = {"full": full, "roots": []}
        try:
            roots = self._ordered_roots()
            for root in roots:
                with self._lock:
                    self._status["current_root"] = root
                root_result = self._sync_root(root, full=full)
                result["roots"].append(root_result)
            self._advance_root_cursor(len(roots))
            self._persist_state()
        except Exception as exc:  # noqa: BLE001 - background worker must report and keep service alive.
            with self._lock:
                self._status["last_error"] = str(exc)
        finally:
            with self._lock:
                self._status.update(
                    {
                        "running": False,
                        "last_finished_at": _now(),
                        "current_root": None,
                        "last_result": result,
                    }
                )

    def _sync_root(self, root: str, full: bool) -> dict[str, Any]:
        resume_after = "" if full else self._scan_cursors.get(root, "")
        index_stats = reindex(
            full=full,
            path_prefix=root,
            max_seconds=settings.auto_sync_reindex_max_seconds,
            resume_after=resume_after,
        )
        if index_stats.timed_out and index_stats.last_path:
            self._scan_cursors[root] = index_stats.last_path
        else:
            self._scan_cursors.pop(root, None)
        self._persist_state()
        batches: list[dict[str, Any]] = []
        max_batches = max(1, settings.auto_sync_max_batches_per_root)
        for _ in range(max_batches):
            compile_stats = compile_pending_wiki(
                path_prefix=root,
                max_files=settings.auto_sync_batch_size,
                publish=True,
            )
            batches.append(compile_stats.__dict__)
            if compile_stats.source_files == 0:
                break
        return {
            "root": root,
            "index": index_stats.__dict__,
            "next_resume_after": self._scan_cursors.get(root, ""),
            "compile_batches": batches,
        }

    def _roots(self) -> list[str]:
        source_config = configured_source()
        if source_config and not source_config.get("enabled"):
            return []
        if settings.auto_sync_roots:
            return list(settings.auto_sync_roots)
        source_root = effective_source_root()
        _, _, exclude_dirs, exclude_keywords = effective_source_limits()
        try:
            if not source_root.exists():
                return []
        except OSError:
            return []
        roots: list[str] = []
        try:
            for path in source_root.iterdir():
                if not path.is_dir():
                    continue
                if (
                    path.name.startswith(".")
                    or path.name in exclude_dirs
                    or any(keyword in path.name.lower() for keyword in exclude_keywords)
                ):
                    continue
                roots.append(path.name)
        except OSError:
            return []
        return sorted(roots)

    def _ordered_roots(self) -> list[str]:
        roots = self._roots()
        if not roots:
            return []
        cursor = self._root_cursor % len(roots)
        return roots[cursor:] + roots[:cursor]

    def _advance_root_cursor(self, root_count: int) -> None:
        if root_count <= 0:
            return
        self._root_cursor = (self._root_cursor + 1) % root_count

    def _load_state(self) -> None:
        path = settings.auto_sync_state_path
        try:
            if not path.exists():
                return
            payload = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("state root must be an object")
            root_cursor = payload.get("root_cursor", 0)
            scan_cursors = payload.get("scan_cursors", {})
            if not isinstance(root_cursor, int) or root_cursor < 0:
                raise ValueError("root_cursor must be a non-negative integer")
            if not isinstance(scan_cursors, dict):
                raise ValueError("scan_cursors must be an object")
            self._root_cursor = root_cursor
            self._scan_cursors = {
                str(root): str(cursor)
                for root, cursor in scan_cursors.items()
                if str(root).strip() and str(cursor).strip()
            }
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            self._root_cursor = 0
            self._scan_cursors = {}
            self._state_error = f"自动同步状态文件无效，已从安全起点重新扫描：{exc}"

    def _persist_state(self) -> None:
        path = settings.auto_sync_state_path
        temporary = path.with_name(
            f".{path.name}.tmp-{os.getpid()}-{threading.get_ident()}"
        )
        payload = {
            "version": 1,
            "root_cursor": self._root_cursor,
            "scan_cursors": self._scan_cursors,
            "updated_at": _now(),
        }
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary.write_text(
                json.dumps(payload, ensure_ascii=False, sort_keys=True),
                encoding="utf-8",
            )
            os.chmod(temporary, 0o600)
            temporary.replace(path)
            self._state_error = None
        except OSError as exc:
            self._state_error = f"自动同步状态无法保存：{exc}"
        finally:
            temporary.unlink(missing_ok=True)
        if hasattr(self, "_status"):
            with self._lock:
                self._status["state_error"] = self._state_error


def _now() -> str:
    return datetime.now(UTC).isoformat()


auto_sync_service = AutoSyncService()
