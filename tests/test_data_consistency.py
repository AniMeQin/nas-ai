from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from nas_ai_service import indexer
from nas_ai_service import wiki
from nas_ai_service.config import settings
from nas_ai_service.indexer import (
    prune_outside_scopes,
    reindex,
    search,
    summary,
)
from nas_ai_service.wiki import (
    compile_pending_wiki,
    compile_wiki,
    publish_run,
    recover_incomplete_publications,
    search_wiki,
)


@pytest.fixture()
def isolated_runtime(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    source_root = tmp_path / "source"
    source_root.mkdir()
    monkeypatch.setattr(settings, "source_root", source_root)
    monkeypatch.setattr(settings, "wiki_root", tmp_path / "wiki")
    monkeypatch.setattr(settings, "schema_root", tmp_path / "schema")
    monkeypatch.setattr(settings, "index_db", tmp_path / "index.sqlite")
    monkeypatch.setattr(settings, "control_db", tmp_path / "control.sqlite")
    monkeypatch.setattr(settings, "hash_on_unchanged", True)
    monkeypatch.setattr(settings, "exclude_dirs", set())
    monkeypatch.setattr(settings, "exclude_keywords", ())
    return source_root


def test_compile_runs_are_unique_and_publish_only_the_requested_scope(
    isolated_runtime: Path,
) -> None:
    (isolated_runtime / "kb-a").mkdir()
    (isolated_runtime / "kb-b").mkdir()
    (isolated_runtime / "kb-a" / "a.txt").write_text(
        "A_SCOPE_UNIQUE_MARKER",
        encoding="utf-8",
    )
    (isolated_runtime / "kb-b" / "b.txt").write_text(
        "B_SCOPE_UNIQUE_MARKER",
        encoding="utf-8",
    )
    reindex(full=True, path_prefix="kb-a")
    reindex(full=True, path_prefix="kb-b")

    run_a = compile_wiki("kb-a", publish=False)
    run_b = compile_wiki("kb-b", publish=False)

    assert run_a.run_id != run_b.run_id
    published = publish_run(run_a.run_id)
    assert published["pages_published"] >= 4
    assert search_wiki("A_SCOPE_UNIQUE_MARKER", path_prefix="kb-a")
    assert search_wiki("B_SCOPE_UNIQUE_MARKER", path_prefix="kb-b") == []


def test_scoped_summary_and_pruning_keep_only_current_knowledge_scope(
    isolated_runtime: Path,
) -> None:
    current = isolated_runtime / "current"
    nested = current / "nested"
    legacy = isolated_runtime / "legacy"
    nested.mkdir(parents=True)
    legacy.mkdir()
    (current / "current.txt").write_text(
        "CURRENT_SCOPE_MARKER",
        encoding="utf-8",
    )
    (nested / "nested.txt").write_text(
        "NESTED_SCOPE_MARKER",
        encoding="utf-8",
    )
    (legacy / "legacy.txt").write_text(
        "LEGACY_SCOPE_MARKER",
        encoding="utf-8",
    )
    reindex(full=True, path_prefix="current")
    reindex(full=True, path_prefix="legacy")
    compile_wiki("current", publish=True)
    compile_wiki("legacy", publish=True)
    legacy_index = settings.wiki_root / "_indexes" / "legacy" / "index.md"
    assert legacy_index.exists()

    scoped = summary(["current", "current/nested"])
    assert scoped["scope_prefixes"] == ["current"]
    assert scoped["files"] == 2
    assert scoped["chunks"] == 2

    pruned = prune_outside_scopes(["current", "current/nested"])

    assert pruned.scopes == ("current",)
    assert pruned.files_deleted == 1
    assert pruned.chunks_deleted == 1
    assert pruned.wiki_pages_deleted >= 4
    assert summary()["files"] == 2
    assert summary()["chunks"] == 2
    assert search("LEGACY_SCOPE_MARKER") == []
    assert search("CURRENT_SCOPE_MARKER")
    assert search_wiki("LEGACY_SCOPE_MARKER") == []
    assert search_wiki("CURRENT_SCOPE_MARKER", path_prefix="current")
    assert not legacy_index.exists()


def test_older_staging_run_remains_publishable_after_same_scope_recompile(
    isolated_runtime: Path,
) -> None:
    scope = isolated_runtime / "same-scope"
    scope.mkdir()
    (scope / "note.txt").write_text("OLDER_STAGE_MARKER", encoding="utf-8")
    reindex(full=True, path_prefix="same-scope")

    older = compile_wiki("same-scope", publish=False)
    newer = compile_wiki("same-scope", publish=False)

    assert older.run_id != newer.run_id
    published = publish_run(older.run_id)
    assert published["pages_published"] == 4
    assert search_wiki("OLDER_STAGE_MARKER", path_prefix="same-scope")


def test_reference_paths_remain_unique_for_sanitized_name_collisions(
    isolated_runtime: Path,
) -> None:
    scope = isolated_runtime / "path-collision"
    scope.mkdir()
    shared_content = "SANITIZED_PATH_COLLISION_MARKER"
    (scope / "same:name.txt").write_text(shared_content, encoding="utf-8")
    (scope / "same?name.txt").write_text(shared_content, encoding="utf-8")
    reindex(full=True, path_prefix="path-collision")

    run = compile_wiki("path-collision", publish=True)
    reference_pages = sorted(
        path.relative_to(settings.wiki_root).as_posix()
        for path in (settings.wiki_root / "references").rglob("*.md")
    )

    assert run.source_files == 2
    assert run.pages_published == 5
    assert len(reference_pages) == 2
    assert reference_pages[0] != reference_pages[1]
    results = search_wiki(shared_content, path_prefix="path-collision")
    assert len([result for result in results if result["page_type"] == "reference"]) == 2


def test_unchanged_size_and_mtime_still_rehashes_content(
    isolated_runtime: Path,
) -> None:
    scope = isolated_runtime / "same-meta"
    scope.mkdir()
    target = scope / "note.txt"
    target.write_text("OLD_CONTENT_MARKER", encoding="utf-8")
    reindex(full=True, path_prefix="same-meta")
    original_stat = target.stat()

    target.write_text("NEW_CONTENT_MARKER", encoding="utf-8")
    os.utime(
        target,
        ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns),
    )
    result = reindex(full=False, path_prefix="same-meta")

    assert result.indexed == 1
    assert search("NEW_CONTENT_MARKER", path_prefix="same-meta")
    assert search("OLD_CONTENT_MARKER", path_prefix="same-meta") == []


def test_chunk_fts_rowids_remain_aligned_across_update_and_delete(
    isolated_runtime: Path,
) -> None:
    scope = isolated_runtime / "fts-rowids"
    scope.mkdir()
    target = scope / "note.txt"
    target.write_text("OLD_FTS_MARKER " * 300, encoding="utf-8")
    reindex(full=True, path_prefix="fts-rowids")

    with indexer.connect() as conn:
        mismatch_count = conn.execute(
            """
            SELECT COUNT(*)
            FROM chunks_fts AS f
            JOIN chunks AS c ON c.id = f.chunk_id
            WHERE f.rowid != c.id
            """
        ).fetchone()[0]
    assert mismatch_count == 0

    target.write_text("NEW_FTS_MARKER " * 300, encoding="utf-8")
    reindex(full=False, path_prefix="fts-rowids")

    assert search("NEW_FTS_MARKER", path_prefix="fts-rowids")
    assert search("OLD_FTS_MARKER", path_prefix="fts-rowids") == []
    with indexer.connect() as conn:
        mismatch_count = conn.execute(
            """
            SELECT COUNT(*)
            FROM chunks_fts AS f
            JOIN chunks AS c ON c.id = f.chunk_id
            WHERE f.rowid != c.id
            """
        ).fetchone()[0]
    assert mismatch_count == 0

    target.unlink()
    reindex(full=False, path_prefix="fts-rowids")

    with indexer.connect() as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM chunks_fts WHERE path = ?",
            ("fts-rowids/note.txt",),
        ).fetchone()[0] == 0


def test_wiki_fts_rowid_migration_and_updates_preserve_search(
    isolated_runtime: Path,
) -> None:
    scope = isolated_runtime / "wiki-fts-rowids"
    scope.mkdir()
    (scope / "note.txt").write_text(
        "WIKI_FTS_ROWID_MARKER",
        encoding="utf-8",
    )
    reindex(full=True, path_prefix="wiki-fts-rowids")
    compile_wiki("wiki-fts-rowids", publish=True)

    with indexer.connect() as conn:
        row = conn.execute(
            """
            SELECT rowid, title, content, path, status, page_id
            FROM wiki_pages_fts
            ORDER BY rowid
            LIMIT 1
            """
        ).fetchone()
        conn.execute("DELETE FROM wiki_pages_fts WHERE rowid = ?", (row["rowid"],))
        conn.execute(
            """
            INSERT INTO wiki_pages_fts(rowid, title, content, path, status, page_id)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                int(row["rowid"]) + 1_000_000,
                row["title"],
                row["content"],
                row["path"],
                row["status"],
                row["page_id"],
            ),
        )
        conn.execute(
            "DELETE FROM index_schema_meta WHERE key = ?",
            ("wiki_fts_rowid_v1",),
        )
        conn.commit()

    with indexer.connect() as conn:
        mismatch_count = conn.execute(
            """
            SELECT COUNT(*)
            FROM wiki_pages_fts AS f
            JOIN wiki_pages AS p ON p.id = f.page_id
            WHERE f.rowid != p.id
            """
        ).fetchone()[0]
    assert mismatch_count == 0

    compile_wiki("wiki-fts-rowids", publish=True)

    assert search_wiki("WIKI_FTS_ROWID_MARKER", path_prefix="wiki-fts-rowids")
    with indexer.connect() as conn:
        mismatch_count = conn.execute(
            """
            SELECT COUNT(*)
            FROM wiki_pages_fts AS f
            JOIN wiki_pages AS p ON p.id = f.page_id
            WHERE f.rowid != p.id
            """
        ).fetchone()[0]
    assert mismatch_count == 0


def test_timed_scan_can_resume_after_last_processed_file(
    isolated_runtime: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scope = isolated_runtime / "resume"
    scope.mkdir()
    for index in range(3):
        (scope / f"{index:03d}.txt").write_text(
            f"RESUME_MARKER_{index}",
            encoding="utf-8",
        )
    real_monotonic = indexer.time.monotonic
    clock = iter((0.0, 0.0, 2.0, 2.0))
    monkeypatch.setattr(indexer.time, "monotonic", lambda: next(clock, 2.0))

    first = reindex(full=False, path_prefix="resume", max_seconds=1)

    assert first.timed_out is True
    assert first.last_path == "resume/000.txt"
    monkeypatch.setattr(indexer.time, "monotonic", real_monotonic)
    second = reindex(
        full=False,
        path_prefix="resume",
        resume_after=first.last_path,
    )
    assert second.indexed == 2
    assert search("RESUME_MARKER_2", path_prefix="resume")


def test_zero_document_scope_removes_synthetic_wiki_pages(
    isolated_runtime: Path,
) -> None:
    scope = isolated_runtime / "empty-after-delete"
    scope.mkdir()
    target = scope / "only.txt"
    target.write_text("DELETED_SCOPE_MARKER", encoding="utf-8")
    reindex(full=True, path_prefix="empty-after-delete")
    compile_wiki("empty-after-delete", publish=True)
    synthetic_index = settings.wiki_root / "_indexes" / "empty-after-delete" / "index.md"
    assert synthetic_index.exists()

    target.unlink()
    reindex(full=False, path_prefix="empty-after-delete")
    cleanup = compile_pending_wiki("empty-after-delete", publish=True)

    assert cleanup.source_files == 0
    assert search_wiki("DELETED_SCOPE_MARKER", path_prefix="empty-after-delete") == []
    assert not synthetic_index.exists()


def test_partial_deletion_refreshes_scope_index_and_keeps_links_valid(
    isolated_runtime: Path,
) -> None:
    scope = isolated_runtime / "partial-delete"
    scope.mkdir()
    deleted = scope / "deleted.txt"
    deleted.write_text("PARTIAL_DELETE_MARKER", encoding="utf-8")
    (scope / "kept.txt").write_text("PARTIAL_KEEP_MARKER", encoding="utf-8")
    reindex(full=True, path_prefix="partial-delete")
    compile_wiki("partial-delete", publish=True)

    deleted.unlink()
    index_stats = reindex(full=False, path_prefix="partial-delete")
    cleanup = compile_pending_wiki(
        "partial-delete",
        publish=True,
        refresh_synthetic=index_stats.deleted > 0,
    )
    index_path = settings.wiki_root / "_indexes" / "partial-delete" / "index.md"
    content = index_path.read_text(encoding="utf-8")

    assert cleanup.source_files == 0
    assert "partial-delete/deleted.txt" not in content
    assert "partial-delete/kept.txt" in content
    for line in content.splitlines():
        if "](" not in line:
            continue
        target = line.split("](", 1)[1].split(")", 1)[0]
        assert (index_path.parent / target).is_file()


def test_pending_batches_progress_and_scope_index_contains_all_pages(
    isolated_runtime: Path,
) -> None:
    scope = isolated_runtime / "batched"
    scope.mkdir()
    for index in range(5):
        (scope / f"{index}.txt").write_text(
            f"BATCHED_MARKER_{index}",
            encoding="utf-8",
        )
    reindex(full=True, path_prefix="batched")

    first = compile_pending_wiki("batched", max_files=2, publish=True)
    second = compile_pending_wiki("batched", max_files=2, publish=True)
    third = compile_pending_wiki("batched", max_files=2, publish=True)
    index_content = (
        settings.wiki_root / "_indexes" / "batched" / "index.md"
    ).read_text(encoding="utf-8")

    assert [first.source_files, second.source_files, third.source_files] == [2, 2, 1]
    assert all(f"`batched/{index}.txt`" in index_content for index in range(5))


def test_full_reindex_does_not_remove_published_wiki_before_republish(
    isolated_runtime: Path,
) -> None:
    scope = isolated_runtime / "full-safe"
    scope.mkdir()
    (scope / "note.txt").write_text("FULL_REINDEX_MARKER", encoding="utf-8")
    reindex(full=True, path_prefix="full-safe")
    compile_wiki("full-safe", publish=True)

    reindex(full=True, path_prefix="full-safe")

    assert search_wiki("FULL_REINDEX_MARKER", path_prefix="full-safe")


def test_publish_rejects_staged_page_checksum_mismatch(
    isolated_runtime: Path,
) -> None:
    scope = isolated_runtime / "tamper"
    scope.mkdir()
    (scope / "note.txt").write_text("SAFE_STAGE_MARKER", encoding="utf-8")
    reindex(full=True, path_prefix="tamper")
    run = compile_wiki("tamper", publish=False)
    staged_reference = next(
        path
        for path in Path(run.staging_root).rglob("*.md")
        if "references" in path.parts
    )
    staged_reference.write_text("tampered", encoding="utf-8")

    with pytest.raises(ValueError, match="checksum mismatch"):
        publish_run(run.run_id)

    assert search_wiki("SAFE_STAGE_MARKER", path_prefix="tamper") == []


def test_publish_rolls_back_files_when_database_update_fails(
    isolated_runtime: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scope = isolated_runtime / "rollback"
    scope.mkdir()
    (scope / "note.txt").write_text("ROLLBACK_MARKER", encoding="utf-8")
    reindex(full=True, path_prefix="rollback")
    run = compile_wiki("rollback", publish=False)
    original_upsert = wiki._upsert_wiki_page

    def fail_published(*args, **kwargs):
        if kwargs.get("status") == "published":
            raise RuntimeError("simulated database write failure")
        return original_upsert(*args, **kwargs)

    monkeypatch.setattr(wiki, "_upsert_wiki_page", fail_published)
    with pytest.raises(RuntimeError, match="database write failure"):
        publish_run(run.run_id)

    assert search_wiki("ROLLBACK_MARKER", path_prefix="rollback") == []
    assert not any(
        path.is_file()
        for path in (settings.wiki_root / "references").rglob("*.md")
    )


def test_startup_recovery_restores_files_from_incomplete_publish(
    isolated_runtime: Path,
) -> None:
    scope = isolated_runtime / "recovery"
    scope.mkdir()
    (scope / "note.txt").write_text("RECOVERY_MARKER", encoding="utf-8")
    reindex(full=True, path_prefix="recovery")
    run = compile_wiki("recovery", publish=False)
    staging_root = Path(run.staging_root)
    manifest = json.loads((staging_root / ".manifest.json").read_text(encoding="utf-8"))
    page_path = manifest["entries"][0]["path"]
    target = settings.wiki_root / page_path
    backup = staging_root / ".publish-backup" / page_path
    target.parent.mkdir(parents=True, exist_ok=True)
    backup.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("partially replaced", encoding="utf-8")
    backup.write_text("previous published content", encoding="utf-8")
    (staging_root / ".publish-journal.json").write_text(
        json.dumps(
            {
                "version": 1,
                "run_id": run.run_id,
                "state": "prepared",
                "targets": [{"path": page_path, "has_backup": True}],
            }
        ),
        encoding="utf-8",
    )

    recovered = recover_incomplete_publications()

    assert recovered == [{"run_id": run.run_id, "status": "rolled_back"}]
    assert target.read_text(encoding="utf-8") == "previous published content"
    assert not (staging_root / ".publish-journal.json").exists()
