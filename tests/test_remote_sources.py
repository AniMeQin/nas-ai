import json
import subprocess
from contextlib import contextmanager
from pathlib import Path

import pytest

from nas_ai_service import remote_sources
from nas_ai_service.remote_sources import (
    _rclone_executable,
    _rclone_config,
    list_remote_directories,
    validate_remote_directory,
)


def test_smb_domain_username_is_split_for_ntlm_authentication() -> None:
    config = _rclone_config(
        {
            "source_type": "smb",
            "endpoint": "nas.example.lan",
            "port": None,
            "username": "EXAMPLE\\reader",
        },
        "obscured-password",
    )

    assert "user = reader\n" in config
    assert "domain = EXAMPLE\n" in config
    assert "user = EXAMPLE\\reader\n" not in config


def test_smb_plain_username_keeps_default_domain_behavior() -> None:
    config = _rclone_config(
        {
            "source_type": "smb",
            "endpoint": "nas.example.lan",
            "port": 445,
            "username": "reader",
        },
        "obscured-password",
    )

    assert "user = reader\n" in config
    assert "domain =" not in config


def test_remote_directory_listing_reads_the_remote_without_a_local_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = {
        "id": 7,
        "source_type": "smb",
        "remote_path": "/Company",
        "exclude_dirs": "#recycle,hidden",
    }
    seen_command: list[str] = []

    def fake_run(
        _source: dict,
        command: list[str],
        *,
        timeout: int,
    ) -> subprocess.CompletedProcess[str]:
        seen_command.extend(command)
        assert timeout == 60
        return subprocess.CompletedProcess(
            command,
            0,
            stdout=json.dumps(
                [
                    {"Name": "Projects", "Path": "Projects", "IsDir": True},
                    {"Name": "#recycle", "Path": "#recycle", "IsDir": True},
                    {"Name": "readme.txt", "Path": "readme.txt", "IsDir": False},
                ]
            ),
            stderr="",
        )

    monkeypatch.setattr(remote_sources, "_run_rclone", fake_run)

    result = list_remote_directories(source, "Team", limit=20)

    assert seen_command == [
        "lsjson",
        "nasai:Company/Team",
        "--dirs-only",
        "--max-depth",
        "1",
    ]
    assert result == {
        "source_id": 7,
        "path": "Team",
        "items": [{"name": "Projects", "path": "Team/Projects", "is_directory": True}],
        "total": 1,
        "has_more": False,
        "next_offset": None,
    }


def test_anonymous_webdav_config_does_not_require_username() -> None:
    config = _rclone_config(
        {
            "source_type": "webdav",
            "endpoint": "https://dav.example.com/public",
            "port": None,
            "username": "",
        },
        "",
    )

    assert "url = https://dav.example.com/public\n" in config
    assert "user =" not in config
    assert "pass =" not in config


def test_webdav_port_is_included_in_url() -> None:
    config = _rclone_config(
        {
            "source_type": "webdav",
            "endpoint": "https://dav.example.com/files",
            "port": 5006,
            "username": "reader",
        },
        "obscured-password",
    )

    assert "url = https://dav.example.com:5006/files\n" in config
    assert "\nport = 5006\n" not in config


def test_webdav_url_keeps_existing_explicit_port() -> None:
    config = _rclone_config(
        {
            "source_type": "webdav",
            "endpoint": "https://dav.example.com:7443/files",
            "port": 5006,
            "username": "reader",
        },
        "obscured-password",
    )

    assert "url = https://dav.example.com:7443/files\n" in config
    assert "\nport = 5006\n" not in config


def test_configured_rclone_binary_uses_exact_executable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    executable = tmp_path / "rclone-modern"
    executable.write_text("#!/bin/sh\n", encoding="utf-8")
    executable.chmod(0o700)
    monkeypatch.setattr(remote_sources.settings, "rclone_binary", str(executable))
    monkeypatch.setattr(
        remote_sources.shutil,
        "which",
        lambda _name: pytest.fail("absolute configured rclone must not use PATH"),
    )

    assert _rclone_executable() == str(executable)


def test_missing_configured_rclone_binary_does_not_fall_back_to_old_path_version(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    missing = tmp_path / "missing-rclone"
    monkeypatch.setattr(remote_sources.settings, "rclone_binary", str(missing))
    monkeypatch.setattr(remote_sources.shutil, "which", lambda _name: "/usr/bin/rclone")

    assert _rclone_executable() is None


def test_remote_knowledge_base_path_must_be_a_directory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = {"id": 7, "source_type": "smb", "remote_path": "Company"}

    def fake_directory(
        _source: dict,
        command: list[str],
        *,
        timeout: int,
    ) -> subprocess.CompletedProcess[str]:
        assert command == ["lsjson", "nasai:Company/Projects", "--stat"]
        assert timeout == 60
        return subprocess.CompletedProcess(
            command,
            0,
            stdout=json.dumps({"Name": "Projects", "IsDir": True}),
            stderr="",
        )

    monkeypatch.setattr(remote_sources, "_run_rclone", fake_directory)
    assert validate_remote_directory(source, "Projects") == "Projects"


def test_remote_refresh_only_syncs_the_knowledge_base_directory(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cache_root = tmp_path / "cache"
    monkeypatch.setattr(remote_sources.settings, "source_cache_root", cache_root)
    seen_command: list[str] = []

    def fake_run(
        _source: dict,
        command: list[str],
        *,
        timeout: int,
    ) -> subprocess.CompletedProcess[str]:
        seen_command.extend(command)
        assert timeout == 3600
        destination = Path(command[2])
        destination.mkdir(parents=True, exist_ok=True)
        (destination / "guide.pdf").write_bytes(b"test")
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, _exc_type, _exc, _traceback):
            return False

        def execute(self, _query: str, _params: tuple):
            return None

        def commit(self) -> None:
            return None

    monkeypatch.setattr(remote_sources, "_run_rclone", fake_run)
    monkeypatch.setattr(remote_sources, "connect_control", FakeConnection)
    result = remote_sources.refresh_remote_source(
        {
            "id": 7,
            "source_type": "smb",
            "remote_path": "Company",
        },
        "Projects/Runbooks",
    )

    assert seen_command[:3] == [
        "sync",
        "nasai:Company/Projects/Runbooks",
        str(cache_root / "7" / "Projects" / "Runbooks"),
    ]
    trash_path = Path(seen_command[seen_command.index("--backup-dir") + 1])
    assert trash_path.parent.name == "Projects"
    assert trash_path.name == "Runbooks"
    assert result["root_path"] == str(cache_root / "7")
    assert result["path_prefix"] == "Projects/Runbooks"
    assert result["remote_read_mode"] == "mirror"
    assert result["downloaded_to_cache"] is True


def test_mount_mode_reads_existing_path_without_syncing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mount_root = tmp_path / "mounted-webdav"
    (mount_root / "Projects").mkdir(parents=True)

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, _exc_type, _exc, _traceback):
            return False

        def execute(self, _query: str, _params: tuple):
            return None

        def commit(self) -> None:
            return None

    monkeypatch.setattr(remote_sources, "connect_control", FakeConnection)
    monkeypatch.setattr(
        remote_sources,
        "refresh_remote_source",
        lambda *_args, **_kwargs: pytest.fail("mount mode must not run rclone sync"),
    )

    with remote_sources.prepare_remote_source(
        {
            "id": 7,
            "source_type": "webdav",
            "remote_read_mode": "mount",
            "root_path": str(mount_root),
            "read_only_required": False,
        },
        "Projects",
    ) as result:
        assert result["root_path"] == str(mount_root)
        assert result["downloaded_to_cache"] is False


def test_mount_mode_dispatches_to_the_existing_read_only_source(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mounted: list[tuple[int, str]] = []

    @contextmanager
    def fake_mount(source: dict, clean_path: str):
        mounted.append((source["id"], clean_path))
        yield {
            "remote_read_mode": "mount",
            "downloaded_to_cache": False,
            "path_prefix": clean_path,
        }

    monkeypatch.setattr(remote_sources, "_mount_remote_source", fake_mount)
    monkeypatch.setattr(
        remote_sources,
        "refresh_remote_source",
        lambda *_args, **_kwargs: pytest.fail("mount mode must not run rclone sync"),
    )

    with remote_sources.prepare_remote_source(
        {
            "id": 7,
            "source_type": "webdav",
            "remote_read_mode": "mount",
        },
        "Projects",
    ) as result:
        assert result["downloaded_to_cache"] is False

    assert mounted == [(7, "Projects")]


def test_mount_mode_rejects_a_writable_source_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mount_root = tmp_path / "mounted-webdav"
    (mount_root / "Projects").mkdir(parents=True)

    with pytest.raises(RuntimeError, match="mount path is writable"):
        with remote_sources._mount_remote_source(
            {
                "id": 7,
                "source_type": "webdav",
                "remote_read_mode": "mount",
                "root_path": str(mount_root),
                "read_only_required": True,
            },
            "Projects",
        ):
            pass


def test_pre_migration_remote_source_keeps_mirror_compatibility() -> None:
    assert remote_sources.remote_read_mode({"source_type": "webdav"}) == "mirror"
