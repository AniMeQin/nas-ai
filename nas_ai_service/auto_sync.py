from __future__ import annotations

import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .config import settings
from .indexer import reindex
from .wiki import compile_pending_wiki, coverage_summary


class AutoSyncService:
    def __init__(self) -> None:
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._run_thread: threading.Thread | None = None
        self._root_cursor = 0
        self._status: dict[str, Any] = {
            "enabled": settings.auto_sync_enabled,
            "running": False,
            "last_started_at": None,
            "last_finished_at": None,
            "last_error": None,
            "current_root": None,
            "last_result": None,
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
        }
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
        index_stats = reindex(
            full=full,
            path_prefix=root,
            max_seconds=settings.auto_sync_reindex_max_seconds,
        )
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
            "compile_batches": batches,
        }

    def _roots(self) -> list[str]:
        if settings.auto_sync_roots:
            return list(settings.auto_sync_roots)
        try:
            if not settings.source_root.exists():
                return []
        except OSError:
            return []
        roots: list[str] = []
        try:
            for path in settings.source_root.iterdir():
                if not path.is_dir():
                    continue
                if path.name.startswith(".") or path.name in settings.exclude_dirs:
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


def _now() -> str:
    return datetime.now(UTC).isoformat()


auto_sync_service = AutoSyncService()
