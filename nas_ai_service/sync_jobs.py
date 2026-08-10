from __future__ import annotations

import json
import logging
import threading
from datetime import UTC, datetime
from typing import Any

from .config import settings
from .control_db import audit_event, connect_control, now_iso
from .indexer import ScopePruneStats, prune_outside_scopes, reindex
from .knowledge import knowledge_stats, list_document_failures
from .management import get_knowledge_base, get_source_record, list_knowledge_bases
from .remote_sources import index_prefix, prepare_remote_source
from .wiki import compile_pending_wiki


_STATE_LOCK = threading.Lock()
_INDEX_LOCK = threading.Lock()
_SOURCE_LOCKS: dict[int, threading.Lock] = {}
logger = logging.getLogger(__name__)


def configured_index_scopes() -> tuple[str, ...]:
    return tuple(
        sorted(
            {
                index_prefix(item, item["path_prefix"])
                for item in list_knowledge_bases()
                if item["enabled"] and item["source_enabled"]
            },
            key=str.casefold,
        )
    )


def reconcile_configured_index(
    *,
    clear_if_unconfigured: bool = False,
) -> ScopePruneStats:
    knowledge_bases = list_knowledge_bases()
    scopes = tuple(
        sorted(
            {
                index_prefix(item, item["path_prefix"])
                for item in knowledge_bases
                if item["enabled"] and item["source_enabled"]
            },
            key=str.casefold,
        )
    )
    if not knowledge_bases and not clear_if_unconfigured:
        return ScopePruneStats(scopes=())
    with _INDEX_LOCK:
        stats = prune_outside_scopes(scopes)
    if stats.files_deleted or stats.wiki_pages_deleted:
        logger.info(
            "removed index data outside configured knowledge scopes: "
            "scopes=%s files=%s chunks=%s wiki_pages=%s",
            stats.scopes,
            stats.files_deleted,
            stats.chunks_deleted,
            stats.wiki_pages_deleted,
        )
        audit_event(
            "system",
            None,
            "index.scope_reconcile",
            target_type="index",
            result="success",
            metadata=stats.__dict__,
        )
    return stats


def trigger_sync(
    kb_id: int,
    requested_by: int | None,
    full: bool = False,
    retry_failed: bool = False,
) -> dict[str, Any]:
    kb = get_knowledge_base(kb_id=kb_id)
    if not kb["enabled"]:
        raise ValueError("knowledge base is disabled")
    if not kb["source_enabled"]:
        raise ValueError("knowledge base source is disabled")
    mode = "full" if full else ("retry_failed" if retry_failed else "incremental")
    now = now_iso()
    active_job_id: int | None = None
    with _STATE_LOCK, connect_control() as conn:
        active = conn.execute(
            """
            SELECT id FROM sync_jobs
            WHERE knowledge_base_id = ? AND status IN ('queued', 'running')
            LIMIT 1
            """,
            (kb_id,),
        ).fetchone()
        if active:
            active_job_id = int(active["id"])
        else:
            cursor = conn.execute(
                """
                INSERT INTO sync_jobs(
                  knowledge_base_id, requested_by, mode, status, progress_json, created_at
                ) VALUES (?, ?, ?, 'queued', '{}', ?)
                """,
                (kb_id, requested_by, mode, now),
            )
            job_id = int(cursor.lastrowid)
            conn.commit()
    if active_job_id is not None:
        job = get_sync_job(active_job_id)
        job["already_running"] = True
        return job
    thread = threading.Thread(
        target=_run_sync,
        args=(job_id, kb, full, retry_failed),
        daemon=True,
    )
    thread.start()
    audit_event(
        "user" if requested_by is not None else "system",
        requested_by,
        "knowledge_base.sync",
        target_type="knowledge_base",
        target_id=kb_id,
        metadata={"job_id": job_id, "mode": mode},
    )
    job = get_sync_job(job_id)
    job["already_running"] = False
    return job


def list_sync_jobs(limit: int = 50) -> list[dict[str, Any]]:
    with connect_control() as conn:
        rows = conn.execute(
            """
            SELECT j.*, k.name AS knowledge_base_name, k.slug AS knowledge_base_slug,
                   u.username AS requested_by_username
            FROM sync_jobs j
            LEFT JOIN knowledge_bases k ON k.id = j.knowledge_base_id
            LEFT JOIN users u ON u.id = j.requested_by
            ORDER BY j.id DESC
            LIMIT ?
            """,
            (max(1, min(limit, 200)),),
        ).fetchall()
    return [_public_job(dict(row)) for row in rows]


def get_sync_job(job_id: int) -> dict[str, Any]:
    with connect_control() as conn:
        row = conn.execute(
            """
            SELECT j.*, k.name AS knowledge_base_name, k.slug AS knowledge_base_slug,
                   u.username AS requested_by_username
            FROM sync_jobs j
            LEFT JOIN knowledge_bases k ON k.id = j.knowledge_base_id
            LEFT JOIN users u ON u.id = j.requested_by
            WHERE j.id = ?
            """,
            (job_id,),
        ).fetchone()
    if row is None:
        raise ValueError("sync job not found")
    return _public_job(dict(row))


def _run_sync(
    job_id: int,
    kb: dict[str, Any],
    full: bool,
    retry_failed: bool = False,
) -> None:
    source = get_source_record(int(kb["source_id"]))
    source_lock = _source_lock(int(source["id"]))
    with source_lock:
        _update_job(job_id, status="running", started_at=now_iso(), progress={"stage": "indexing"})
        try:
            with prepare_remote_source(source, kb["path_prefix"]) as source_refresh:
                _update_job(job_id, progress={"stage": "indexing", "source": source_refresh})
                with _INDEX_LOCK:
                    index_stats = reindex(
                        full=full,
                        path_prefix=kb["path_prefix"],
                        source_config=source,
                        retry_failed=retry_failed,
                    )
                    scope_cleanup = prune_outside_scopes(configured_index_scopes())
                    _update_job(
                        job_id,
                        progress={
                            "stage": "compiling",
                            "source": source_refresh,
                            "index": index_stats.__dict__,
                            "scope_cleanup": scope_cleanup.__dict__,
                        },
                    )
                    compile_stats = compile_pending_wiki(
                        path_prefix=index_prefix(source, kb["path_prefix"]),
                        max_files=settings.compile_max_files,
                        publish=True,
                        llm_profile_id=kb.get("llm_profile_id"),
                        refresh_synthetic=bool(
                            index_stats.deleted or index_stats.failed
                        ),
                    )
            current_stats = knowledge_stats(kb)
            failure_details = list_document_failures(kb, limit=20)
            warning_count = int(failure_details["total"])
            progress = {
                "stage": "completed",
                "source": source_refresh,
                "index": index_stats.__dict__,
                "compile": compile_stats.__dict__,
                "remaining_pending": current_stats["pending_files"],
                "failures": {
                    "count": warning_count,
                    "items": failure_details["items"],
                },
            }
            _update_job(
                job_id,
                status="completed_with_warnings" if warning_count else "completed",
                finished_at=now_iso(),
                progress=progress,
            )
            audit_event(
                "system",
                None,
                "knowledge_base.sync.complete",
                target_type="knowledge_base",
                target_id=kb["id"],
                result="warning" if warning_count else "success",
                metadata={"job_id": job_id, "failure_count": warning_count},
            )
        except Exception as exc:  # noqa: BLE001 - background jobs must record a terminal state.
            _update_job(
                job_id,
                status="failed",
                finished_at=now_iso(),
                error=str(exc)[:1000],
                progress={"stage": "failed"},
            )
            audit_event(
                "system",
                None,
                "knowledge_base.sync.fail",
                target_type="knowledge_base",
                target_id=kb["id"],
                result="failed",
                metadata={"job_id": job_id, "error_type": type(exc).__name__},
            )


def _source_lock(source_id: int) -> threading.Lock:
    with _STATE_LOCK:
        return _SOURCE_LOCKS.setdefault(source_id, threading.Lock())


def _update_job(
    job_id: int,
    *,
    status: str | None = None,
    started_at: str | None = None,
    finished_at: str | None = None,
    progress: dict[str, Any] | None = None,
    error: str | None = None,
) -> None:
    assignments: list[str] = []
    params: list[Any] = []
    for column, value in (
        ("status", status),
        ("started_at", started_at),
        ("finished_at", finished_at),
        ("error", error),
    ):
        if value is not None:
            assignments.append(f"{column} = ?")
            params.append(value)
    if progress is not None:
        assignments.append("progress_json = ?")
        params.append(json.dumps(progress, ensure_ascii=False, sort_keys=True))
    if not assignments:
        return
    params.append(job_id)
    with connect_control() as conn:
        conn.execute(f"UPDATE sync_jobs SET {', '.join(assignments)} WHERE id = ?", params)
        conn.commit()


def _public_job(job: dict[str, Any]) -> dict[str, Any]:
    result = dict(job)
    raw_progress = result.pop("progress_json", "{}")
    try:
        result["progress"] = json.loads(raw_progress)
    except json.JSONDecodeError:
        result["progress"] = {}
    return result


class ManagedSyncScheduler:
    def __init__(self) -> None:
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._status_lock = threading.Lock()
        self._last_poll_at: str | None = None
        self._last_success_at: str | None = None
        self._last_error_at: str | None = None
        self._last_error_type: str | None = None
        self._last_error: str | None = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._recover_interrupted_jobs()
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._loop,
            name="nas-ai-managed-sync",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def status(self, *, include_error: bool = False) -> dict[str, Any]:
        with self._status_lock:
            result: dict[str, Any] = {
                "running": bool(self._thread and self._thread.is_alive()),
                "poll_interval_seconds": max(10, settings.managed_sync_poll_seconds),
                "last_poll_at": self._last_poll_at,
                "last_success_at": self._last_success_at,
                "last_error_at": self._last_error_at,
                "last_error_type": self._last_error_type,
            }
            if include_error:
                result["last_error"] = self._last_error
        return result

    def _record_poll_success(self, polled_at: str) -> None:
        with self._status_lock:
            self._last_poll_at = polled_at
            self._last_success_at = now_iso()

    def _record_poll_failure(self, polled_at: str, exc: Exception) -> None:
        with self._status_lock:
            self._last_poll_at = polled_at
            self._last_error_at = now_iso()
            self._last_error_type = type(exc).__name__
            self._last_error = str(exc)[:1000]

    def _loop(self) -> None:
        try:
            reconcile_configured_index()
        except Exception:
            logger.exception("configured index scope reconciliation failed")
        while not self._stop.is_set():
            polled_at = now_iso()
            try:
                self._schedule_due_jobs()
            except Exception as exc:  # noqa: BLE001 - the scheduler must survive transient failures.
                self._record_poll_failure(polled_at, exc)
                logger.exception("managed sync scheduler poll failed; retrying")
            else:
                self._record_poll_success(polled_at)
            self._stop.wait(max(10, settings.managed_sync_poll_seconds))

    def _schedule_due_jobs(self) -> None:
        with connect_control() as conn:
            rows = conn.execute(
                """
                SELECT k.id, s.sync_interval_seconds,
                       MAX(COALESCE(j.finished_at, j.created_at)) AS last_job_at
                FROM knowledge_bases k
                JOIN sources s ON s.id = k.source_id
                LEFT JOIN sync_jobs j ON j.knowledge_base_id = k.id
                WHERE k.enabled = 1 AND k.auto_sync = 1 AND s.enabled = 1
                GROUP BY k.id, s.sync_interval_seconds
                ORDER BY k.id
                """
            ).fetchall()
        now = datetime.now(UTC)
        for row in rows:
            last_job_at = row["last_job_at"]
            if last_job_at:
                try:
                    last = datetime.fromisoformat(str(last_job_at).replace("Z", "+00:00"))
                except ValueError:
                    last = now
                if (now - last).total_seconds() < int(row["sync_interval_seconds"]):
                    continue
            try:
                trigger_sync(int(row["id"]), requested_by=None, full=False)
            except ValueError:
                continue

    def _recover_interrupted_jobs(self) -> None:
        recovered_at = now_iso()
        with connect_control() as conn:
            conn.execute(
                """
                UPDATE sync_jobs
                SET status = 'failed', error = ?, finished_at = ?
                WHERE status IN ('queued', 'running')
                """,
                ("service restarted before the sync job completed", recovered_at),
            )
            conn.commit()


managed_sync_scheduler = ManagedSyncScheduler()
