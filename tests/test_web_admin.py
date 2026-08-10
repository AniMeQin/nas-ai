from __future__ import annotations

import hashlib
import io
import shutil
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from nas_ai_service.config import settings
from nas_ai_service.control_db import connect_control
from nas_ai_service.indexer import connect, reindex
from nas_ai_service.main import app
from nas_ai_service.management import get_source_record, save_knowledge_base, save_source
from nas_ai_service import knowledge


@pytest.fixture()
def client() -> TestClient:
    test_root = Path(settings.control_db).parent
    for path in (
        settings.index_db,
        Path(f"{settings.index_db}-wal"),
        Path(f"{settings.index_db}-shm"),
        settings.control_db,
        Path(f"{settings.control_db}-wal"),
        Path(f"{settings.control_db}-shm"),
    ):
        path.unlink(missing_ok=True)
    for path in (settings.source_root, settings.wiki_root, settings.schema_root, settings.output_root):
        if path.exists():
            shutil.rmtree(path)
    (settings.source_root / "team-a").mkdir(parents=True)
    (settings.source_root / "team-b").mkdir(parents=True)
    (settings.source_root / "scope_%").mkdir(parents=True)
    (settings.source_root / "scope-evil").mkdir(parents=True)
    (settings.source_root / "team-a" / "alpha.txt").write_text(
        "alphaunique knowledge belongs only to team A",
        encoding="utf-8",
    )
    (settings.source_root / "team-b" / "beta.txt").write_text(
        "betaunique knowledge belongs only to team B",
        encoding="utf-8",
    )
    (settings.source_root / "scope_%" / "safe.txt").write_text(
        "wildcardsafe belongs to the literal percent and underscore directory",
        encoding="utf-8",
    )
    (settings.source_root / "scope-evil" / "evil.txt").write_text(
        "wildcardevil must never cross the literal directory scope",
        encoding="utf-8",
    )
    outside = test_root / "outside.txt"
    outside.write_text("outsidesymlinksecret must never be indexed", encoding="utf-8")
    (settings.source_root / "team-a" / "leak.txt").symlink_to(outside)
    assert test_root.name.startswith("nas-ai-tests-")
    with TestClient(app) as test_client:
        yield test_client


def _setup(client: TestClient) -> str:
    response = client.post(
        "/auth/setup",
        json={
            "username": "admin",
            "password": "AdminPassword!2026",
            "setup_token": "test-setup-token",
        },
    )
    assert response.status_code == 200, response.text
    return response.json()["csrf_token"]


def _csrf(value: str) -> dict[str, str]:
    return {"X-CSRF-Token": value}


def test_login_admin_configuration_and_scoped_agent_api(client: TestClient) -> None:
    status = client.get("/auth/status")
    assert status.status_code == 200
    assert status.headers["cache-control"] == "no-store"
    assert status.headers["x-frame-options"] == "DENY"
    assert status.json()["initialized"] is False
    public_health = client.get("/health")
    assert public_health.status_code == 200
    assert "index_db" not in public_health.json()
    private_health = client.get(
        "/health",
        headers={"Authorization": "Bearer legacy-test-token"},
    )
    assert "index_db" in private_health.json()
    login_page = client.get("/login")
    assert login_page.status_code == 200
    assert login_page.headers["cache-control"] == "no-store"
    assert "/assets/admin.css?v=0.8.0" in login_page.text
    assert "/assets/login.js?v=0.5.1" in login_page.text
    assert "登录 · Atlas NAS AI" in login_page.text
    assert "/assets/brand/logo/atlas-app-icon-256.png" in login_page.text
    assert "[hidden] { display: none !important; }" in client.get("/assets/admin.css").text
    admin_page = client.get("/admin")
    assert admin_page.status_code == 200
    assert "/assets/admin.js?v=0.8.0" in admin_page.text
    assert "/assets/admin.css?v=0.8.0" in admin_page.text
    assert "Atlas · NAS AI 控制台" in admin_page.text
    assert admin_page.text.count('class="atlas-feature-card"') == 6
    assert 'data-page-panel="guide"' in admin_page.text
    assert "nas-ai-knowledge" in admin_page.text
    assert "/api/v1/skills/nas-ai-knowledge/download" in admin_page.text
    assert 'id="overviewFlow"' in admin_page.text
    assert 'id="importantJobsOnly"' in admin_page.text
    assert "仅看有变更或失败" in admin_page.text
    assert 'id="graphTable"' in admin_page.text
    assert "知识关系文档、主题和相关文档表" in admin_page.text
    assert "✓</span><span>服务已连接" in admin_page.text
    admin_script = client.get("/assets/admin.js").text
    assert "测试中…" in admin_script
    assert "失败原因：" in admin_script
    assert "已连接" in admin_script
    assert "未测试" in admin_script
    assert "尚未检查" not in admin_script
    assert "完成首次同步" in admin_script
    assert "isEmptySyncJob" in admin_script
    assert "连续无变化任务已折叠" in admin_script
    assert "renderGraphTable" in admin_script
    assert "当前知识库文档" in admin_script
    assert "response_mode" in admin_script
    assert "copySkillUrl" in admin_script
    assert "查看密钥" in admin_script
    assert "已加密保留" in admin_script
    brand_icon = client.get("/assets/brand/logo/atlas-app-icon-64.png")
    assert brand_icon.status_code == 200
    assert brand_icon.headers["content-type"] == "image/png"
    brand_hero = client.get("/assets/brand/web/atlas-hero.jpg")
    assert brand_hero.status_code == 200
    assert brand_hero.headers["content-type"] == "image/jpeg"

    skill_manifest = client.get("/api/v1/skills/nas-ai-knowledge")
    assert skill_manifest.status_code == 200
    assert skill_manifest.headers["cache-control"] == "no-store"
    manifest = skill_manifest.json()
    assert manifest["name"] == "nas-ai-knowledge"
    assert manifest["format"] == "codex-skill"
    assert manifest["credentials_included"] is False
    assert manifest["endpoints"]["download"].endswith("/download")
    assert "SKILL.md" in manifest["files"]

    skill_markdown = client.get("/api/v1/skills/nas-ai-knowledge/SKILL.md")
    assert skill_markdown.status_code == 200
    assert skill_markdown.headers["content-type"].startswith("text/markdown")
    assert skill_markdown.text.startswith("---\nname: nas-ai-knowledge")
    assert "response_mode=compact" in skill_markdown.text

    skill_download = client.get("/api/v1/skills/nas-ai-knowledge/download")
    assert skill_download.status_code == 200
    assert skill_download.headers["content-type"] == "application/zip"
    assert 'filename="nas-ai-knowledge.zip"' in skill_download.headers["content-disposition"]
    assert hashlib.sha256(skill_download.content).hexdigest() == manifest["sha256"]
    with zipfile.ZipFile(io.BytesIO(skill_download.content)) as archive:
        names = set(archive.namelist())
        assert "nas-ai-knowledge/SKILL.md" in names
        assert "nas-ai-knowledge/scripts/nas_ai_compact.py" in names
        assert "nas-ai-knowledge/references/agent-api.md" in names
        assert not any(name.endswith((".env", ".sqlite")) for name in names)

    assert client.get("/").status_code == 200
    assert client.get("/docs").status_code == 404
    assert client.get("/openapi.json").status_code == 404
    assert client.get("/legacy").status_code == 404
    assert client.get("/graph").status_code == 404

    wrong = client.post(
        "/auth/setup",
        json={
            "username": "admin",
            "password": "AdminPassword!2026",
            "setup_token": "wrong-token",
        },
    )
    assert wrong.status_code == 403
    unicode_wrong = client.post(
        "/auth/setup",
        json={
            "username": "admin",
            "password": "AdminPassword!2026",
            "setup_token": "错误令牌",
        },
    )
    assert unicode_wrong.status_code == 403
    csrf = _setup(client)
    assert client.get("/auth/me").json()["user"]["role"] == "admin"

    source_payload = {
        "name": "Test NAS",
        "source_type": "local_mount",
        "root_path": str(settings.source_root),
        "enabled": True,
        "read_only_required": False,
        "exclude_dirs": [],
        "exclude_keywords": [],
        "max_file_mb": 10,
        "max_extract_chars": 10000,
    }
    assert client.put("/admin/api/source", json=source_payload).status_code == 403
    source_response = client.put(
        "/admin/api/source",
        headers=_csrf(csrf),
        json=source_payload,
    )
    assert source_response.status_code == 200, source_response.text
    source_id = source_response.json()["source"]["id"]
    source_check = client.post("/admin/api/source/test", headers=_csrf(csrf))
    assert source_check.status_code == 200
    assert source_check.json()["ok"] is True

    model_response = client.post(
        "/admin/api/models",
        headers=_csrf(csrf),
        json={
            "name": "Encrypted Test Model",
            "api_mode": "chat_completions",
            "base_url": "https://example.invalid/v1",
            "model": "example-model",
            "api_key": "provider-secret-value",
            "timeout_seconds": 5,
            "max_input_chars": 1000,
            "enabled": True,
        },
    )
    assert model_response.status_code == 200, model_response.text
    assert "provider-secret-value" not in model_response.text
    assert model_response.json()["profile"]["has_api_key"] is True
    with connect_control() as connection:
        secret = connection.execute("SELECT ciphertext FROM secrets").fetchone()["ciphertext"]
    assert "provider-secret-value" not in secret

    kb_response = client.post(
        "/admin/api/knowledge-bases",
        headers=_csrf(csrf),
        json={
            "name": "Team A Knowledge",
            "slug": "team-a",
            "source_id": source_id,
            "path_prefix": "team-a",
            "llm_profile_id": None,
            "retrieval_mode": "raw",
            "published_only": True,
            "enabled": True,
            "auto_sync": False,
        },
    )
    assert kb_response.status_code == 200, kb_response.text
    kb_id = kb_response.json()["knowledge_base"]["id"]
    wildcard_kb_response = client.post(
        "/admin/api/knowledge-bases",
        headers=_csrf(csrf),
        json={
            "name": "Literal Wildcard Path",
            "slug": "wildcard-scope",
            "source_id": source_id,
            "path_prefix": "scope_%",
            "llm_profile_id": None,
            "retrieval_mode": "raw",
            "published_only": True,
            "enabled": True,
            "auto_sync": False,
        },
    )
    assert wildcard_kb_response.status_code == 200, wildcard_kb_response.text
    wildcard_kb_id = wildcard_kb_response.json()["knowledge_base"]["id"]

    legacy_headers = {"Authorization": "Bearer legacy-test-token"}
    assert client.post(
        "/admin/reindex?path_prefix=team-a&full=true",
        headers=legacy_headers,
    ).status_code == 200
    assert client.post(
        "/admin/reindex?path_prefix=team-b&full=true",
        headers=legacy_headers,
    ).status_code == 200
    assert client.post(
        "/admin/reindex?path_prefix=scope_%25&full=true",
        headers=legacy_headers,
    ).status_code == 200
    assert client.post(
        "/admin/reindex?path_prefix=scope-evil&full=true",
        headers=legacy_headers,
    ).status_code == 200
    dashboard = client.get("/admin/api/dashboard")
    assert dashboard.status_code == 200
    assert set(dashboard.json()["index"]["scope_prefixes"]) == {
        "team-a",
        "scope_%",
    }
    assert dashboard.json()["index"]["files"] == 2
    assert dashboard.json()["index"]["chunks"] == 2

    client_response = client.post(
        "/admin/api/api-clients",
        headers=_csrf(csrf),
        json={
            "name": "Scoped Agent",
            "rate_limit_per_minute": 20,
            "scopes": [
                {
                    "knowledge_base_id": kb_id,
                    "permissions": ["search", "query", "status"],
                },
                {
                    "knowledge_base_id": wildcard_kb_id,
                    "permissions": ["search"],
                },
            ],
        },
    )
    assert client_response.status_code == 200, client_response.text
    assert client_response.headers["cache-control"] == "no-store"
    api_key = client_response.json()["api_key"]
    assert api_key.startswith("nasai_")
    with connect_control() as connection:
        stored_client = connection.execute(
            "SELECT id, key_prefix, key_hash FROM api_clients"
        ).fetchone()
        stored_secret = connection.execute(
            "SELECT ciphertext FROM secrets WHERE name = ?",
            (f"api_client:{stored_client['key_prefix']}:api_key",),
        ).fetchone()
    client_id = stored_client["id"]
    stored_hash = stored_client["key_hash"]
    assert api_key not in stored_hash
    assert stored_secret is not None
    assert api_key not in stored_secret["ciphertext"]

    listed_clients = client.get("/admin/api/api-clients")
    assert listed_clients.status_code == 200
    assert listed_clients.json()["items"][0]["key_retrievable"] is True
    revealed = client.get(f"/admin/api/api-clients/{client_id}/key")
    assert revealed.status_code == 200
    assert revealed.headers["cache-control"] == "no-store"
    assert revealed.json() == {
        "ok": True,
        "available": True,
        "api_key": api_key,
    }
    with connect_control() as connection:
        audit = connection.execute(
            """
            SELECT metadata_json
            FROM audit_events
            WHERE action = 'api_client.key.view'
            ORDER BY id DESC
            LIMIT 1
            """
        ).fetchone()
        connection.execute("UPDATE users SET role = 'viewer' WHERE username = 'admin'")
        connection.commit()
    assert audit is not None
    assert api_key not in audit["metadata_json"]
    assert client.get(f"/admin/api/api-clients/{client_id}/key").status_code == 403
    with connect_control() as connection:
        connection.execute("UPDATE users SET role = 'admin' WHERE username = 'admin'")
        connection.commit()

    agent_headers = {"Authorization": f"Bearer {api_key}"}
    allowed = client.post(
        "/api/v1/team-a/search",
        headers=agent_headers,
        json={"query": "alphaunique", "limit": 5},
    )
    assert allowed.status_code == 200, allowed.text
    assert allowed.json()["results"]
    assert all(item["path"].startswith("team-a/") for item in allowed.json()["results"])
    full_query = client.post(
        "/api/v1/team-a/query",
        headers=agent_headers,
        json={"query": "alphaunique"},
    )
    assert full_query.status_code == 200, full_query.text
    assert full_query.json()["response_mode"] == "full"
    assert full_query.json()["results"][0]["content"]
    compact_query = client.post(
        "/api/v1/team-a/query",
        headers=agent_headers,
        json={
            "query": "alphaunique",
            "limit": 3,
            "response_mode": "compact",
            "max_context_chars": 6000,
        },
    )
    assert compact_query.status_code == 200, compact_query.text
    compact_payload = compact_query.json()
    assert compact_payload["response_mode"] == "compact"
    assert compact_payload["context"]
    assert compact_payload["citations"]
    assert "content" not in compact_payload["results"][0]
    assert compact_payload["results"][0]["locator"].startswith("source:")
    symlink_leak = client.post(
        "/api/v1/team-a/search",
        headers=agent_headers,
        json={"query": "outsidesymlinksecret", "limit": 5},
    )
    assert symlink_leak.status_code == 200
    assert symlink_leak.json()["results"] == []

    leaked = client.post(
        "/api/v1/team-a/search",
        headers=agent_headers,
        json={"query": "betaunique", "limit": 5},
    )
    assert leaked.status_code == 200
    assert leaked.json()["results"] == []
    wildcard_leak = client.post(
        "/api/v1/wildcard-scope/search",
        headers=agent_headers,
        json={"query": "wildcardevil", "limit": 5},
    )
    assert wildcard_leak.status_code == 200
    assert wildcard_leak.json()["results"] == []
    assert client.get("/api/v1/team-a/graph", headers=agent_headers).status_code == 403
    assert client.get("/api/v1/team-b/status", headers=agent_headers).status_code == 403

    documents = client.get("/api/v1/team-a/documents", headers=agent_headers)
    assert documents.status_code == 200
    assert documents.json()["items"]
    assert all(item["path"].startswith("team-a/") for item in documents.json()["items"])

    (settings.source_root / "team-a" / "alpha.txt").unlink()
    cleanup = client.post(
        "/admin/reindex?path_prefix=team-a&full=false",
        headers=legacy_headers,
    )
    assert cleanup.status_code == 200
    assert cleanup.json()["deleted"] == 1
    after_delete = client.post(
        "/api/v1/team-a/search",
        headers=agent_headers,
        json={"query": "alphaunique", "limit": 5},
    )
    assert after_delete.json()["results"] == []

    rotated = client.post(
        f"/admin/api/api-clients/{client_id}/rotate",
        headers=_csrf(csrf),
    )
    assert rotated.status_code == 200
    rotated_key = rotated.json()["api_key"]
    assert rotated_key != api_key
    assert client.get(f"/admin/api/api-clients/{client_id}/key").json()["api_key"] == rotated_key
    with connect_control() as connection:
        rotated_prefix = connection.execute(
            "SELECT key_prefix FROM api_clients WHERE id = ?",
            (client_id,),
        ).fetchone()["key_prefix"]
        old_secret = connection.execute(
            "SELECT 1 FROM secrets WHERE name = ?",
            (f"api_client:{stored_client['key_prefix']}:api_key",),
        ).fetchone()
        new_secret = connection.execute(
            "SELECT ciphertext FROM secrets WHERE name = ?",
            (f"api_client:{rotated_prefix}:api_key",),
        ).fetchone()
    assert old_secret is None
    assert new_secret is not None
    assert rotated_key not in new_secret["ciphertext"]
    assert client.get("/api/v1/knowledge-bases", headers=agent_headers).status_code == 401

    disabled = client.post(
        f"/admin/api/api-clients/{client_id}/enabled",
        headers=_csrf(csrf),
        json={"enabled": False},
    )
    assert disabled.status_code == 200
    assert client.get(f"/admin/api/api-clients/{client_id}/key").json()["api_key"] == rotated_key
    rotated_headers = {"Authorization": f"Bearer {rotated_key}"}
    assert client.get("/api/v1/knowledge-bases", headers=rotated_headers).status_code == 401

    logout = client.post("/auth/logout", headers=_csrf(csrf))
    assert logout.status_code == 200
    assert client.get("/auth/me").status_code == 401


def test_compact_query_context_limits_content_and_keeps_citations(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        knowledge,
        "retrieve",
        lambda *_args, **_kwargs: [
            {
                "source_kind": "raw",
                "path": "team-a/long.txt",
                "chunk_no": 0,
                "score": 0.1,
                "content": "alpha " * 500,
            }
        ],
    )
    result = knowledge.query_context(
        {"id": 1, "slug": "team-a", "name": "Team A"},
        "alpha",
        limit=3,
        response_mode="compact",
        max_context_chars=500,
    )
    assert result["context_truncated"] is True
    assert len(result["context"]) <= 500
    assert result["citations"] == [
        {
            "source_kind": "raw",
            "source_path": "team-a/long.txt",
            "locator": "source:team-a/long.txt#0",
        }
    ]
    assert "content" not in result["results"][0]


def test_historical_api_key_without_encrypted_copy_is_reported_unavailable(
    client: TestClient,
) -> None:
    _setup(client)
    now = datetime.now(UTC).isoformat()
    with connect_control() as connection:
        user_id = connection.execute(
            "SELECT id FROM users WHERE username = 'admin'"
        ).fetchone()["id"]
        cursor = connection.execute(
            """
            INSERT INTO api_clients(
              name, key_prefix, key_hash, enabled, expires_at,
              rate_limit_per_minute, created_by, created_at, updated_at
            ) VALUES (?, ?, ?, 1, NULL, 60, ?, ?, ?)
            """,
            ("Historical Agent", "deadbeef", "0" * 64, user_id, now, now),
        )
        connection.commit()
        client_id = cursor.lastrowid

    listed = client.get("/admin/api/api-clients")
    assert listed.status_code == 200
    assert listed.json()["items"][0]["key_retrievable"] is False
    revealed = client.get(f"/admin/api/api-clients/{client_id}/key")
    assert revealed.status_code == 200
    assert revealed.json()["available"] is False
    assert revealed.json()["api_key"] is None


def test_minimax_anthropic_configuration_is_validated_before_save(
    client: TestClient,
) -> None:
    csrf = _setup(client)
    response = client.post(
        "/admin/api/models",
        headers=_csrf(csrf),
        json={
            "name": "Invalid MiniMax Profile",
            "api_mode": "chat_completions",
            "auth_mode": "api_key",
            "base_url": "https://api.minimaxi.com/anthropic",
            "model": "M3",
            "api_key": "test-provider-key",
            "timeout_seconds": 5,
            "max_input_chars": 1000,
            "enabled": True,
        },
    )

    assert response.status_code == 400
    assert "Anthropic Messages" in response.json()["detail"]


def test_password_login_and_invalid_path_rejected(client: TestClient) -> None:
    _setup(client)
    client.cookies.clear()
    bad_login = client.post("/auth/login", json={"username": "admin", "password": "wrong"})
    assert bad_login.status_code == 401
    login = client.post(
        "/auth/login",
        json={"username": "admin", "password": "AdminPassword!2026"},
    )
    assert login.status_code == 200
    csrf = login.json()["csrf_token"]
    source_payload = {
        "name": "Test NAS",
        "source_type": "local_mount",
        "root_path": str(settings.source_root),
        "enabled": True,
        "read_only_required": False,
        "exclude_dirs": [],
        "exclude_keywords": [],
        "max_file_mb": 10,
        "max_extract_chars": 10000,
    }
    strict_source = source_payload | {"read_only_required": True}
    assert client.put(
        "/admin/api/source",
        headers=_csrf(csrf),
        json=strict_source,
    ).status_code == 200
    strict_check = client.post("/admin/api/source/test", headers=_csrf(csrf))
    assert strict_check.status_code == 200
    assert strict_check.json()["ok"] is False
    assert strict_check.json()["check"]["writable"] is True
    source = client.put("/admin/api/source", headers=_csrf(csrf), json=source_payload).json()["source"]
    invalid = client.post(
        "/admin/api/knowledge-bases",
        headers=_csrf(csrf),
        json={
            "name": "Escape Attempt",
            "slug": "escape-attempt",
            "source_id": source["id"],
            "path_prefix": "../outside",
            "retrieval_mode": "raw",
            "published_only": True,
            "enabled": True,
            "auto_sync": False,
        },
    )
    assert invalid.status_code == 400

    missing_root = Path(settings.source_root).parent / "missing-source-root"
    assert not missing_root.exists()
    source_payload["root_path"] = str(missing_root)
    updated = client.put("/admin/api/source", headers=_csrf(csrf), json=source_payload)
    assert updated.status_code == 200
    failed_sync = client.post(
        "/admin/reindex?path_prefix=team-a&full=false",
        headers={"Authorization": "Bearer legacy-test-token"},
    )
    assert failed_sync.status_code == 400
    assert not missing_root.exists()


def test_multiple_sources_are_isolated_and_remote_credentials_are_hidden(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    csrf = _setup(client)
    first = client.post(
        "/admin/api/sources",
        headers=_csrf(csrf),
        json={
            "name": "Primary NAS",
            "source_type": "local_mount",
            "root_path": str(settings.source_root),
            "read_only_required": False,
            "sync_interval_seconds": 300,
        },
    )
    assert first.status_code == 200, first.text
    first_source = first.json()["source"]

    second_root = Path(settings.control_db).parent / "second-source"
    (second_root / "team-a").mkdir(parents=True)
    (second_root / "team-a" / "alpha.txt").write_text(
        "secondarysourceunique belongs only to the second NAS",
        encoding="utf-8",
    )
    second = client.post(
        "/admin/api/sources",
        headers=_csrf(csrf),
        json={
            "name": "Secondary NAS",
            "source_type": "local_mount",
            "root_path": str(second_root),
            "read_only_required": False,
            "sync_interval_seconds": 600,
        },
    )
    assert second.status_code == 200, second.text
    second_source = second.json()["source"]
    assert second_source["path_namespace"] == f"@source-{second_source['id']}"

    reindex(path_prefix="team-a", source_config=get_source_record(first_source["id"]))
    reindex(path_prefix="team-a", source_config=get_source_record(second_source["id"]))
    with connect() as connection:
        paths = {row["path"] for row in connection.execute("SELECT path FROM files")}
    assert "team-a/alpha.txt" in paths
    assert f"@source-{second_source['id']}/team-a/alpha.txt" in paths

    no_auth_model = client.post(
        "/admin/api/models",
        headers=_csrf(csrf),
        json={
            "name": "Local model",
            "api_mode": "chat_completions",
            "auth_mode": "none",
            "base_url": "http://127.0.0.1:11434/v1",
            "model": "local-model",
            "api_key": "",
            "enabled": True,
        },
    )
    assert no_auth_model.status_code == 200, no_auth_model.text
    assert no_auth_model.json()["profile"]["auth_mode"] == "none"

    remote = client.post(
        "/admin/api/sources",
        headers=_csrf(csrf),
        json={
            "name": "Remote WebDAV",
            "source_type": "webdav",
            "remote_read_mode": "mount",
            "root_path": str(settings.source_root),
            "endpoint": "https://nas.example.invalid/dav",
            "remote_path": "documents",
            "username": "reader",
            "credential": "remote-source-secret",
            "sync_interval_seconds": 300,
            "read_only_required": False,
        },
    )
    assert remote.status_code == 200, remote.text
    assert "remote-source-secret" not in remote.text
    remote_source = remote.json()["source"]
    assert remote_source["has_credential"] is True
    assert remote_source["remote_read_mode"] == "mount"
    legacy_update = client.put(
        f"/admin/api/sources/{remote_source['id']}",
        headers=_csrf(csrf),
        json={
            "name": "Remote WebDAV",
            "source_type": "webdav",
            "root_path": str(settings.source_root),
            "endpoint": "https://nas.example.invalid/dav",
            "remote_path": "documents",
            "username": "reader",
            "credential": "",
            "sync_interval_seconds": 300,
            "read_only_required": False,
        },
    )
    assert legacy_update.status_code == 200, legacy_update.text
    assert legacy_update.json()["source"]["remote_read_mode"] == "mount"
    monkeypatch.setattr("nas_ai_service.remote_sources.shutil.which", lambda _name: None)
    check = client.post(
        f"/admin/api/sources/{remote_source['id']}/test",
        headers=_csrf(csrf),
    )
    assert check.status_code == 200
    assert check.json()["ok"] is False
    assert "rclone" in check.json()["error"]


def test_remote_directory_tree_and_knowledge_base_creation_do_not_require_cache(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    csrf = _setup(client)
    remote = client.post(
        "/admin/api/sources",
        headers=_csrf(csrf),
        json={
            "name": "Remote SMB",
            "source_type": "smb",
            "endpoint": "nas.example.invalid",
            "remote_path": "Company",
            "username": "EXAMPLE\\reader",
            "credential": "remote-source-secret",
            "sync_interval_seconds": 300,
        },
    )
    assert remote.status_code == 200, remote.text
    source = remote.json()["source"]
    assert not Path(source["root_path"]).exists()

    def fake_remote_tree(
        _source: dict,
        relative_path: str,
        *,
        limit: int,
        offset: int,
    ) -> dict:
        assert relative_path == ""
        assert limit == 200
        assert offset == 0
        return {
            "source_id": source["id"],
            "path": "",
            "items": [{"name": "Projects", "path": "Projects", "is_directory": True}],
            "total": 1,
            "has_more": False,
            "next_offset": None,
        }

    monkeypatch.setattr("nas_ai_service.management.list_remote_directories", fake_remote_tree)
    monkeypatch.setattr(
        "nas_ai_service.management.validate_remote_directory",
        lambda _source, relative_path: relative_path.strip("/"),
    )

    tree = client.get(f"/admin/api/sources/{source['id']}/tree")
    assert tree.status_code == 200, tree.text
    assert tree.json()["items"][0]["path"] == "Projects"

    created = client.post(
        "/admin/api/knowledge-bases",
        headers=_csrf(csrf),
        json={
            "name": "Remote projects",
            "slug": "remote-projects",
            "source_id": source["id"],
            "path_prefix": "Projects",
            "retrieval_mode": "wiki_first",
            "published_only": True,
            "enabled": True,
            "auto_sync": False,
        },
    )
    assert created.status_code == 200, created.text
    assert created.json()["knowledge_base"]["path_prefix"] == "Projects"

    def failed_remote_tree(
        _source: dict,
        _relative_path: str,
        *,
        limit: int,
        offset: int,
    ) -> dict:
        assert limit == 200
        assert offset == 0
        raise RuntimeError("The attempted logon is invalid")

    monkeypatch.setattr("nas_ai_service.management.list_remote_directories", failed_remote_tree)
    failed_tree = client.get(f"/admin/api/sources/{source['id']}/tree")
    assert failed_tree.status_code == 503
    assert failed_tree.json()["detail"] == "SMB 登录失败，请检查域、用户名和密码。"


def test_local_directory_tree_supports_pagination(client: TestClient) -> None:
    csrf = _setup(client)
    for index in range(205):
        (settings.source_root / f"bulk-{index:03d}").mkdir()
    source = client.put(
        "/admin/api/source",
        headers=_csrf(csrf),
        json={
            "name": "Paged Local NAS",
            "source_type": "local_mount",
            "root_path": str(settings.source_root),
            "enabled": True,
            "read_only_required": False,
            "exclude_dirs": [],
            "exclude_keywords": [],
            "max_file_mb": 10,
            "max_extract_chars": 10000,
        },
    ).json()["source"]

    first = client.get(f"/admin/api/sources/{source['id']}/tree")
    second = client.get(
        f"/admin/api/sources/{source['id']}/tree",
        params={"offset": 200},
    )

    assert first.status_code == 200
    assert len(first.json()["items"]) == 200
    assert first.json()["has_more"] is True
    assert first.json()["next_offset"] == 200
    assert second.status_code == 200
    assert second.json()["has_more"] is False
    assert len(first.json()["items"]) + len(second.json()["items"]) == first.json()["total"]


def test_sync_request_reuses_active_job(client: TestClient) -> None:
    csrf = _setup(client)
    source = client.put(
        "/admin/api/source",
        headers=_csrf(csrf),
        json={
            "name": "Test NAS",
            "source_type": "local_mount",
            "root_path": str(settings.source_root),
            "enabled": True,
            "read_only_required": False,
            "exclude_dirs": [],
            "exclude_keywords": [],
            "max_file_mb": 10,
            "max_extract_chars": 10000,
        },
    )
    assert source.status_code == 200, source.text
    source_id = source.json()["source"]["id"]
    knowledge_base = client.post(
        "/admin/api/knowledge-bases",
        headers=_csrf(csrf),
        json={
            "name": "Team A Knowledge",
            "slug": "team-a",
            "source_id": source_id,
            "path_prefix": "team-a",
            "retrieval_mode": "raw",
            "published_only": True,
            "enabled": True,
            "auto_sync": False,
        },
    )
    assert knowledge_base.status_code == 200, knowledge_base.text
    kb_id = knowledge_base.json()["knowledge_base"]["id"]

    with connect_control() as connection:
        cursor = connection.execute(
            """
            INSERT INTO sync_jobs(
              knowledge_base_id, requested_by, mode, status,
              progress_json, started_at, created_at
            ) VALUES (?, NULL, 'incremental', 'running', ?, datetime('now'), datetime('now'))
            """,
            (kb_id, '{"stage":"indexing"}'),
        )
        active_job_id = int(cursor.lastrowid)
        connection.commit()

    response = client.post(
        f"/admin/api/knowledge-bases/{kb_id}/sync",
        headers=_csrf(csrf),
    )
    assert response.status_code == 200, response.text
    assert response.json()["job"]["id"] == active_job_id
    assert response.json()["job"]["already_running"] is True
    with connect_control() as connection:
        active_count = connection.execute(
            """
            SELECT COUNT(*) AS count
            FROM sync_jobs
            WHERE knowledge_base_id = ? AND status IN ('queued', 'running')
            """,
            (kb_id,),
        ).fetchone()["count"]
    assert active_count == 1


def test_webdav_mount_mode_indexes_existing_read_only_path_without_mirroring(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _setup(client)
    monkeypatch.setattr(
        "nas_ai_service.management.validate_remote_directory",
        lambda _source, relative_path: relative_path.strip("/"),
    )
    source = save_source(
        {
            "name": "Mounted WebDAV",
            "source_type": "webdav",
            "remote_read_mode": "mount",
            "root_path": str(settings.source_root),
            "endpoint": "https://nas.example.invalid/dav",
            "remote_path": "documents",
            "read_only_required": False,
            "enabled": True,
            "exclude_dirs": [],
            "exclude_keywords": [],
            "max_file_mb": 10,
            "max_extract_chars": 10000,
        }
    )
    kb = save_knowledge_base(
        {
            "name": "Mounted WebDAV KB",
            "slug": "mounted-webdav",
            "source_id": source["id"],
            "path_prefix": "team-a",
            "retrieval_mode": "raw",
            "published_only": True,
            "enabled": True,
            "auto_sync": False,
        }
    )

    from nas_ai_service import remote_sources, sync_jobs

    monkeypatch.setattr(
        remote_sources,
        "refresh_remote_source",
        lambda *_args, **_kwargs: pytest.fail("mount mode must not mirror remote files"),
    )
    with connect_control() as connection:
        cursor = connection.execute(
            """
            INSERT INTO sync_jobs(
              knowledge_base_id, requested_by, mode, status, progress_json, created_at
            ) VALUES (?, NULL, 'full', 'queued', '{}', datetime('now'))
            """,
            (kb["id"],),
        )
        job_id = int(cursor.lastrowid)
        connection.commit()

    sync_jobs._run_sync(job_id, kb, full=True)
    job = sync_jobs.get_sync_job(job_id)

    assert job["status"] == "completed"
    assert job["progress"]["source"]["remote_read_mode"] == "mount"
    assert job["progress"]["source"]["downloaded_to_cache"] is False
    assert job["progress"]["index"]["indexed"] == 1
    with connect() as connection:
        paths = [
            row["path"]
            for row in connection.execute("SELECT path FROM files ORDER BY path")
        ]
    assert paths == ["team-a/alpha.txt"]


def test_knowledge_base_configuration_removes_old_global_index_cache(
    client: TestClient,
) -> None:
    csrf = _setup(client)
    source = client.put(
        "/admin/api/source",
        headers=_csrf(csrf),
        json={
            "name": "Scoped NAS",
            "source_type": "local_mount",
            "root_path": str(settings.source_root),
            "enabled": True,
            "read_only_required": False,
            "exclude_dirs": [],
            "exclude_keywords": [],
            "max_file_mb": 10,
            "max_extract_chars": 10000,
        },
    ).json()["source"]
    legacy_headers = {"Authorization": "Bearer legacy-test-token"}
    assert client.post(
        "/admin/reindex?path_prefix=team-a&full=true",
        headers=legacy_headers,
    ).status_code == 200
    assert client.post(
        "/admin/reindex?path_prefix=team-b&full=true",
        headers=legacy_headers,
    ).status_code == 200
    with connect() as connection:
        assert connection.execute("SELECT COUNT(*) FROM files").fetchone()[0] == 2

    created = client.post(
        "/admin/api/knowledge-bases",
        headers=_csrf(csrf),
        json={
            "name": "Current Team A",
            "slug": "current-team-a",
            "source_id": source["id"],
            "path_prefix": "team-a",
            "retrieval_mode": "raw",
            "published_only": True,
            "enabled": True,
            "auto_sync": False,
        },
    )

    assert created.status_code == 200, created.text
    assert created.json()["index_cleanup"]["files_deleted"] == 1
    assert (settings.source_root / "team-b" / "beta.txt").exists()
    dashboard = client.get("/admin/api/dashboard").json()
    assert dashboard["index"]["files"] == 1
    assert dashboard["index"]["scope_prefixes"] == ["team-a"]
    with connect() as connection:
        paths = [
            row["path"]
            for row in connection.execute("SELECT path FROM files ORDER BY path")
        ]
    assert paths == ["team-a/alpha.txt"]


def test_failed_reparse_removes_stale_search_chunks(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    csrf = _setup(client)
    source_payload = {
        "name": "Test NAS",
        "source_type": "local_mount",
        "root_path": str(settings.source_root),
        "enabled": True,
        "read_only_required": False,
        "exclude_dirs": [],
        "exclude_keywords": [],
        "max_file_mb": 10,
        "max_extract_chars": 10000,
    }
    assert client.put("/admin/api/source", headers=_csrf(csrf), json=source_payload).status_code == 200
    legacy_headers = {"Authorization": "Bearer legacy-test-token"}
    assert client.post(
        "/admin/reindex?path_prefix=team-a&full=true",
        headers=legacy_headers,
    ).status_code == 200
    initial = client.post(
        "/search",
        headers=legacy_headers,
        json={"query": "alphaunique", "limit": 5},
    )
    assert initial.json()["results"]

    target = settings.source_root / "team-a" / "alpha.txt"
    target.write_text("changed content that now fails extraction", encoding="utf-8")
    from nas_ai_service import indexer

    original_extract = indexer.extract_text

    def fail_target(path: Path, max_chars=None):
        if path.name == "alpha.txt":
            raise ValueError("simulated parser failure")
        return original_extract(path, max_chars=max_chars)

    monkeypatch.setattr(indexer, "extract_text", fail_target)
    retry = client.post(
        "/admin/reindex?path_prefix=team-a&full=false",
        headers=legacy_headers,
    )
    assert retry.status_code == 200
    assert retry.json()["failed"] == 1
    unchanged_retry = client.post(
        "/admin/reindex?path_prefix=team-a&full=false",
        headers=legacy_headers,
    )
    assert unchanged_retry.status_code == 200
    assert unchanged_retry.json()["failed"] == 0
    assert unchanged_retry.json()["deferred_failed"] == 1
    forced_retry = client.post(
        "/admin/reindex?path_prefix=team-a&full=false&retry_failed=true",
        headers=legacy_headers,
    )
    assert forced_retry.status_code == 200
    assert forced_retry.json()["failed"] == 1
    stale = client.post(
        "/search",
        headers=legacy_headers,
        json={"query": "alphaunique", "limit": 5},
    )
    assert stale.json()["results"] == []


def test_scan_error_does_not_reconcile_documents_as_deleted(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    csrf = _setup(client)
    source_payload = {
        "name": "Test NAS",
        "source_type": "local_mount",
        "root_path": str(settings.source_root),
        "enabled": True,
        "read_only_required": False,
        "exclude_dirs": [],
        "exclude_keywords": [],
        "max_file_mb": 10,
        "max_extract_chars": 10000,
    }
    assert client.put("/admin/api/source", headers=_csrf(csrf), json=source_payload).status_code == 200
    legacy_headers = {"Authorization": "Bearer legacy-test-token"}
    assert client.post(
        "/admin/reindex?path_prefix=team-a&full=true",
        headers=legacy_headers,
    ).status_code == 200

    from nas_ai_service import indexer

    def broken_scan(_root, _max_file_mb, _exclude_dirs, _exclude_keywords, on_error=None):
        assert on_error is not None
        on_error(OSError("simulated NAS scan failure"))
        return iter(())

    monkeypatch.setattr(indexer, "iter_supported_files", broken_scan)
    retry = client.post(
        "/admin/reindex?path_prefix=team-a&full=false",
        headers=legacy_headers,
    )
    assert retry.status_code == 200
    assert retry.json()["failed"] == 1
    assert retry.json()["deleted"] == 0
    retained = client.post(
        "/search",
        headers=legacy_headers,
        json={"query": "alphaunique", "limit": 5},
    )
    assert retained.json()["results"]


def test_managed_scheduler_waits_from_job_completion(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _setup(client)
    source = save_source(
        {
            "name": "Scheduler Source",
            "source_type": "local_mount",
            "root_path": str(settings.source_root),
            "enabled": True,
            "read_only_required": False,
            "exclude_dirs": [],
            "exclude_keywords": [],
            "max_file_mb": 10,
            "max_extract_chars": 10000,
            "sync_interval_seconds": 300,
        }
    )
    kb = save_knowledge_base(
        {
            "name": "Scheduler KB",
            "slug": "scheduler-kb",
            "source_id": source["id"],
            "path_prefix": "team-a",
            "retrieval_mode": "raw",
            "published_only": True,
            "enabled": True,
            "auto_sync": False,
        }
    )
    now = datetime.now(UTC)
    with connect_control() as connection:
        connection.execute(
            """
            INSERT INTO sync_jobs(
              knowledge_base_id, requested_by, mode, status, progress_json,
              started_at, finished_at, created_at
            ) VALUES (?, NULL, 'incremental', 'completed', '{}', ?, ?, ?)
            """,
            (
                kb["id"],
                (now - timedelta(minutes=10)).isoformat(),
                (now - timedelta(seconds=5)).isoformat(),
                (now - timedelta(minutes=10)).isoformat(),
            ),
        )
        connection.execute(
            "UPDATE knowledge_bases SET auto_sync = 1 WHERE id = ?",
            (kb["id"],),
        )
        connection.commit()

    from nas_ai_service import sync_jobs

    triggered: list[int] = []
    monkeypatch.setattr(
        sync_jobs,
        "trigger_sync",
        lambda kb_id, requested_by, full=False: triggered.append(kb_id),
    )
    scheduler = sync_jobs.ManagedSyncScheduler()
    scheduler._schedule_due_jobs()
    assert triggered == []

    with connect_control() as connection:
        connection.execute(
            "UPDATE sync_jobs SET finished_at = ? WHERE knowledge_base_id = ?",
            ((now - timedelta(seconds=301)).isoformat(), kb["id"]),
        )
        connection.commit()
    scheduler._schedule_due_jobs()
    assert kb["id"] in triggered


def test_managed_sync_scheduler_survives_poll_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from nas_ai_service import sync_jobs

    class TwoPolls:
        def __init__(self) -> None:
            self.completed = 0

        def is_set(self) -> bool:
            return self.completed >= 2

        def wait(self, _timeout: float) -> bool:
            self.completed += 1
            return False

    attempts = 0

    def schedule() -> None:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("temporary database failure")

    scheduler = sync_jobs.ManagedSyncScheduler()
    scheduler._stop = TwoPolls()  # type: ignore[assignment]
    monkeypatch.setattr(scheduler, "_schedule_due_jobs", schedule)
    monkeypatch.setattr(sync_jobs, "reconcile_configured_index", lambda: None)

    scheduler._loop()

    status = scheduler.status(include_error=True)
    assert attempts == 2
    assert status["last_success_at"] is not None
    assert status["last_error_type"] == "RuntimeError"
    assert status["last_error"] == "temporary database failure"
