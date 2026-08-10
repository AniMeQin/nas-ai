from __future__ import annotations

import json
import sqlite3
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from . import llm
from .api_clients import (
    create_api_client,
    get_api_client_key,
    list_api_clients,
    rotate_api_client,
    set_api_client_enabled,
)
from .auth import SessionContext, require_admin, require_csrf, require_operator, require_session
from .control_db import audit_event, connect_control, now_iso
from .indexer import summary
from .knowledge import knowledge_graph, knowledge_stats, list_documents, retrieve
from .management import (
    create_source,
    delete_source,
    delete_knowledge_base,
    delete_llm_profile,
    get_source,
    list_sources,
    list_knowledge_bases,
    list_llm_profiles,
    save_knowledge_base,
    save_llm_profile,
    save_source,
    source_tree,
    test_source,
)
from .secret_store import SecretStoreUnavailable, secret_store_ready
from .remote_sources import index_prefix
from .sync_jobs import (
    list_sync_jobs,
    managed_sync_scheduler,
    reconcile_configured_index,
    trigger_sync,
)


router = APIRouter(prefix="/admin/api", tags=["admin-console"])


class SourcePayload(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    source_type: Literal["local_mount", "smb", "webdav", "sftp"] = "local_mount"
    remote_read_mode: Literal["mount", "mirror"] | None = None
    root_path: str = Field(default="", max_length=2000)
    endpoint: str = Field(default="", max_length=2000)
    port: int | None = Field(default=None, ge=1, le=65535)
    remote_path: str = Field(default="", max_length=2000)
    username: str = Field(default="", max_length=500)
    credential: str = Field(default="", max_length=4000)
    cache_path: str = Field(default="", max_length=2000)
    sync_interval_seconds: int = Field(default=300, ge=60, le=3600)
    verify_tls: bool = True
    enabled: bool = True
    read_only_required: bool = True
    exclude_dirs: list[str] = Field(default_factory=list)
    exclude_keywords: list[str] = Field(default_factory=list)
    max_file_mb: int = Field(default=80, ge=1, le=2048)
    max_extract_chars: int = Field(default=120000, ge=1000, le=5_000_000)


class LlmPayload(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    api_mode: Literal["disabled", "chat_completions", "anthropic_messages"] = "disabled"
    auth_mode: Literal["api_key", "bearer_token", "none"] = "api_key"
    base_url: str = Field(default="", max_length=2000)
    model: str = Field(default="", max_length=300)
    api_key: str = Field(default="", max_length=4000)
    timeout_seconds: int = Field(default=60, ge=1, le=600)
    max_input_chars: int = Field(default=9000, ge=100, le=500_000)
    enabled: bool = True


class KnowledgeBasePayload(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    slug: str = Field(min_length=2, max_length=63)
    source_id: int = Field(gt=0)
    path_prefix: str = Field(min_length=1, max_length=1000)
    llm_profile_id: int | None = None
    retrieval_mode: Literal["wiki_first", "raw", "wiki"] = "wiki_first"
    published_only: bool = True
    enabled: bool = True
    auto_sync: bool = False


class ClientScopePayload(BaseModel):
    knowledge_base_id: int = Field(gt=0)
    permissions: list[Literal["search", "query", "graph", "status"]]


class ClientPayload(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    expires_at: str | None = Field(default=None, max_length=100)
    rate_limit_per_minute: int = Field(default=60, ge=1, le=6000)
    scopes: list[ClientScopePayload] = Field(min_length=1)


class TogglePayload(BaseModel):
    enabled: bool


class SearchPayload(BaseModel):
    query: str = Field(min_length=1, max_length=500)
    limit: int = Field(default=8, ge=1, le=30)


@router.get("/dashboard")
def dashboard(context: SessionContext = Depends(require_session)) -> dict:
    sources = list_sources()
    source = sources[0] if sources else None
    knowledge_bases = list_knowledge_bases()
    enabled_scopes = [
        index_prefix(item, item["path_prefix"])
        for item in knowledge_bases
        if item["enabled"] and item["source_enabled"]
    ]
    clients = list_api_clients()
    models = list_llm_profiles()
    return {
        "user": {"id": context.user_id, "username": context.username, "role": context.role},
        "source": source,
        "index": summary(enabled_scopes),
        "counts": {
            "knowledge_bases": len(knowledge_bases),
            "enabled_knowledge_bases": sum(1 for item in knowledge_bases if item["enabled"]),
            "llm_profiles": len(models),
            "api_clients": len(clients),
            "enabled_api_clients": sum(1 for item in clients if item["enabled"]),
            "sources": len(sources),
            "enabled_sources": sum(1 for item in sources if item["enabled"]),
        },
        "secret_store_ready": secret_store_ready(),
        "managed_sync": managed_sync_scheduler.status(include_error=True),
        "recent_jobs": list_sync_jobs(10),
    }


@router.get("/source")
def read_source(_context: SessionContext = Depends(require_session)) -> dict:
    return {"source": get_source()}


@router.get("/sources")
def read_sources(_context: SessionContext = Depends(require_session)) -> dict:
    return {"items": list_sources()}


@router.post("/sources")
def add_source(
    payload: SourcePayload,
    context: SessionContext = Depends(require_csrf),
) -> dict:
    require_admin(context)
    try:
        source = create_source(payload.model_dump())
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except (ValueError, sqlite3.IntegrityError) as exc:
        _raise_bad_request(exc)
    audit_event("user", context.user_id, "source.create", target_type="source", target_id=source["id"])
    return {"ok": True, "source": source}


@router.put("/sources/{source_id}")
def edit_source(
    source_id: int,
    payload: SourcePayload,
    context: SessionContext = Depends(require_csrf),
) -> dict:
    require_admin(context)
    try:
        source = save_source(payload.model_dump(), source_id=source_id)
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except (ValueError, sqlite3.IntegrityError) as exc:
        _raise_bad_request(exc)
    audit_event("user", context.user_id, "source.update", target_type="source", target_id=source_id)
    return {"ok": True, "source": source}


@router.delete("/sources/{source_id}")
def remove_source(source_id: int, context: SessionContext = Depends(require_csrf)) -> dict:
    require_admin(context)
    try:
        delete_source(source_id)
    except (ValueError, sqlite3.IntegrityError) as exc:
        _raise_bad_request(exc)
    audit_event("user", context.user_id, "source.delete", target_type="source", target_id=source_id)
    return {"ok": True}


@router.post("/sources/{source_id}/test")
def check_source_by_id(
    source_id: int,
    context: SessionContext = Depends(require_csrf),
) -> dict:
    require_operator(context)
    try:
        result = test_source(source_id)
    except ValueError as exc:
        _raise_bad_request(exc)
    audit_event(
        "user",
        context.user_id,
        "source.test",
        target_type="source",
        target_id=source_id,
        result="success" if result["ok"] else "failed",
    )
    return result


@router.get("/sources/{source_id}/tree")
def read_source_tree_by_id(
    source_id: int,
    path: str = Query(default="", max_length=1000),
    offset: int = Query(default=0, ge=0, le=1_000_000),
    _context: SessionContext = Depends(require_session),
) -> dict:
    try:
        return source_tree(path, offset=offset, source_id=source_id)
    except RuntimeError as exc:
        _raise_remote_unavailable(exc)
    except ValueError as exc:
        _raise_bad_request(exc)


@router.put("/source")
def update_source(
    payload: SourcePayload,
    context: SessionContext = Depends(require_csrf),
) -> dict:
    require_admin(context)
    try:
        source = save_source(payload.model_dump())
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except (ValueError, sqlite3.IntegrityError) as exc:
        _raise_bad_request(exc)
    audit_event("user", context.user_id, "source.update", target_type="source", target_id=source["id"])
    return {"ok": True, "source": source}


@router.post("/source/test")
def check_source(context: SessionContext = Depends(require_csrf)) -> dict:
    require_operator(context)
    try:
        result = test_source()
    except ValueError as exc:
        _raise_bad_request(exc)
    audit_event(
        "user",
        context.user_id,
        "source.test",
        target_type="source",
        target_id=result["source"]["id"],
        result="success" if result["ok"] else "failed",
    )
    return result


@router.get("/source/tree")
def read_source_tree(
    path: str = Query(default="", max_length=1000),
    offset: int = Query(default=0, ge=0, le=1_000_000),
    _context: SessionContext = Depends(require_session),
) -> dict:
    try:
        return source_tree(path, offset=offset)
    except ValueError as exc:
        _raise_bad_request(exc)


@router.get("/models")
def read_models(_context: SessionContext = Depends(require_session)) -> dict:
    return {"items": list_llm_profiles()}


@router.post("/models")
def create_model(
    payload: LlmPayload,
    context: SessionContext = Depends(require_csrf),
) -> dict:
    require_admin(context)
    try:
        profile = save_llm_profile(payload.model_dump())
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except (ValueError, sqlite3.IntegrityError) as exc:
        _raise_bad_request(exc)
    audit_event("user", context.user_id, "llm_profile.create", target_type="llm_profile", target_id=profile["id"])
    return {"ok": True, "profile": profile}


@router.put("/models/{profile_id}")
def update_model(
    profile_id: int,
    payload: LlmPayload,
    context: SessionContext = Depends(require_csrf),
) -> dict:
    require_admin(context)
    try:
        profile = save_llm_profile(payload.model_dump(), profile_id=profile_id)
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except (ValueError, sqlite3.IntegrityError) as exc:
        _raise_bad_request(exc)
    audit_event("user", context.user_id, "llm_profile.update", target_type="llm_profile", target_id=profile_id)
    return {"ok": True, "profile": profile}


@router.delete("/models/{profile_id}")
def remove_model(profile_id: int, context: SessionContext = Depends(require_csrf)) -> dict:
    require_admin(context)
    try:
        delete_llm_profile(profile_id)
    except ValueError as exc:
        _raise_bad_request(exc)
    audit_event("user", context.user_id, "llm_profile.delete", target_type="llm_profile", target_id=profile_id)
    return {"ok": True}


@router.post("/models/{profile_id}/test")
def check_model(profile_id: int, context: SessionContext = Depends(require_csrf)) -> dict:
    require_operator(context)
    try:
        result = llm.test_profile(profile_id)
    except (ValueError, RuntimeError) as exc:
        _raise_bad_request(exc)
    tested_at = now_iso()
    with connect_control() as conn:
        conn.execute(
            """
            UPDATE llm_profiles
            SET last_status = ?, last_error = ?, last_tested_at = ?, updated_at = ?
            WHERE id = ?
            """,
            (
                "ok" if result["ok"] else "error",
                None if result["ok"] else result["message"],
                tested_at,
                tested_at,
                profile_id,
            ),
        )
        conn.commit()
    audit_event(
        "user",
        context.user_id,
        "llm_profile.test",
        target_type="llm_profile",
        target_id=profile_id,
        result="success" if result["ok"] else "failed",
    )
    return result


@router.get("/knowledge-bases")
def read_knowledge_bases(_context: SessionContext = Depends(require_session)) -> dict:
    items = list_knowledge_bases()
    for item in items:
        item["stats"] = knowledge_stats(item)
    return {"items": items}


@router.post("/knowledge-bases")
def create_knowledge_base(
    payload: KnowledgeBasePayload,
    context: SessionContext = Depends(require_csrf),
) -> dict:
    require_operator(context)
    try:
        kb = save_knowledge_base(payload.model_dump())
        cleanup = reconcile_configured_index()
    except RuntimeError as exc:
        _raise_remote_unavailable(exc)
    except (ValueError, sqlite3.IntegrityError) as exc:
        _raise_bad_request(exc)
    audit_event("user", context.user_id, "knowledge_base.create", target_type="knowledge_base", target_id=kb["id"])
    return {"ok": True, "knowledge_base": kb, "index_cleanup": cleanup.__dict__}


@router.put("/knowledge-bases/{kb_id}")
def update_knowledge_base(
    kb_id: int,
    payload: KnowledgeBasePayload,
    context: SessionContext = Depends(require_csrf),
) -> dict:
    require_operator(context)
    try:
        kb = save_knowledge_base(payload.model_dump(), kb_id=kb_id)
        cleanup = reconcile_configured_index()
    except RuntimeError as exc:
        _raise_remote_unavailable(exc)
    except (ValueError, sqlite3.IntegrityError) as exc:
        _raise_bad_request(exc)
    audit_event("user", context.user_id, "knowledge_base.update", target_type="knowledge_base", target_id=kb_id)
    return {"ok": True, "knowledge_base": kb, "index_cleanup": cleanup.__dict__}


@router.delete("/knowledge-bases/{kb_id}")
def remove_knowledge_base(kb_id: int, context: SessionContext = Depends(require_csrf)) -> dict:
    require_admin(context)
    try:
        delete_knowledge_base(kb_id)
        cleanup = reconcile_configured_index(clear_if_unconfigured=True)
    except ValueError as exc:
        _raise_bad_request(exc)
    audit_event("user", context.user_id, "knowledge_base.delete", target_type="knowledge_base", target_id=kb_id)
    return {"ok": True, "index_cleanup": cleanup.__dict__}


@router.post("/knowledge-bases/{kb_id}/sync")
def sync_knowledge_base(
    kb_id: int,
    full: bool = Query(default=False),
    retry_failed: bool = Query(default=False),
    context: SessionContext = Depends(require_csrf),
) -> dict:
    require_operator(context)
    try:
        job = trigger_sync(
            kb_id,
            context.user_id,
            full=full,
            retry_failed=retry_failed,
        )
    except ValueError as exc:
        _raise_bad_request(exc)
    return {"ok": True, "job": job}


@router.get("/knowledge-bases/{kb_id}/documents")
def read_documents(
    kb_id: int,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=100),
    query: str | None = Query(default=None, max_length=200),
    failures_only: bool = Query(default=False),
    _context: SessionContext = Depends(require_session),
) -> dict:
    try:
        kb = _get_kb(kb_id)
        return list_documents(
            kb,
            page=page,
            page_size=page_size,
            query=query,
            failures_only=failures_only,
        )
    except ValueError as exc:
        _raise_bad_request(exc)


@router.post("/knowledge-bases/{kb_id}/search")
def preview_search(
    kb_id: int,
    payload: SearchPayload,
    _context: SessionContext = Depends(require_session),
) -> dict:
    try:
        kb = _get_kb(kb_id)
        return {"query": payload.query, "results": retrieve(kb, payload.query, payload.limit)}
    except ValueError as exc:
        _raise_bad_request(exc)


@router.get("/knowledge-bases/{kb_id}/graph")
def preview_graph(
    kb_id: int,
    max_pages: int = Query(default=80, ge=1, le=200),
    max_topics: int = Query(default=60, ge=1, le=120),
    _context: SessionContext = Depends(require_session),
) -> dict:
    try:
        kb = _get_kb(kb_id)
        return knowledge_graph(kb, max_pages=max_pages, max_topics=max_topics)
    except ValueError as exc:
        _raise_bad_request(exc)


@router.get("/api-clients")
def read_api_clients(_context: SessionContext = Depends(require_session)) -> dict:
    return {"items": list_api_clients()}


@router.post("/api-clients")
def create_client(payload: ClientPayload, context: SessionContext = Depends(require_csrf)) -> dict:
    require_admin(context)
    try:
        client, api_key = create_api_client(payload.model_dump(), context.user_id)
    except SecretStoreUnavailable as exc:
        _raise_api_key_store_unavailable(exc)
    except (ValueError, sqlite3.IntegrityError) as exc:
        _raise_bad_request(exc)
    return {
        "ok": True,
        "client": client,
        "api_key": api_key,
        "warning": "This API key is stored encrypted and can be viewed later by an administrator.",
    }


@router.get("/api-clients/{client_id}/key")
def read_client_key(
    client_id: int,
    context: SessionContext = Depends(require_session),
) -> dict:
    require_admin(context)
    try:
        api_key = get_api_client_key(client_id)
    except SecretStoreUnavailable as exc:
        _raise_api_key_store_unavailable(exc)
    except ValueError as exc:
        _raise_bad_request(exc)
    audit_event(
        "user",
        context.user_id,
        "api_client.key.view",
        target_type="api_client",
        target_id=client_id,
        metadata={"available": api_key is not None},
    )
    if api_key is None:
        return {
            "ok": True,
            "available": False,
            "api_key": None,
            "reason": "This historical API key was created before encrypted retention was enabled.",
        }
    return {"ok": True, "available": True, "api_key": api_key}


@router.post("/api-clients/{client_id}/rotate")
def rotate_client(client_id: int, context: SessionContext = Depends(require_csrf)) -> dict:
    require_admin(context)
    try:
        client, api_key = rotate_api_client(client_id, context.user_id)
    except SecretStoreUnavailable as exc:
        _raise_api_key_store_unavailable(exc)
    except (ValueError, sqlite3.IntegrityError) as exc:
        _raise_bad_request(exc)
    return {
        "ok": True,
        "client": client,
        "api_key": api_key,
        "warning": "The previous API key is invalid. The current key is stored encrypted for administrator access.",
    }


@router.post("/api-clients/{client_id}/enabled")
def toggle_client(
    client_id: int,
    payload: TogglePayload,
    context: SessionContext = Depends(require_csrf),
) -> dict:
    require_admin(context)
    try:
        client = set_api_client_enabled(client_id, payload.enabled, context.user_id)
    except ValueError as exc:
        _raise_bad_request(exc)
    return {"ok": True, "client": client}


@router.get("/jobs")
def read_jobs(
    limit: int = Query(default=50, ge=1, le=200),
    _context: SessionContext = Depends(require_session),
) -> dict:
    return {"items": list_sync_jobs(limit)}


@router.get("/audit")
def read_audit(
    limit: int = Query(default=100, ge=1, le=500),
    _context: SessionContext = Depends(require_session),
) -> dict:
    with connect_control() as conn:
        rows = conn.execute(
            "SELECT * FROM audit_events ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
    items = []
    for row in rows:
        item = dict(row)
        raw_metadata = item.pop("metadata_json", "{}")
        try:
            item["metadata"] = json.loads(raw_metadata)
        except json.JSONDecodeError:
            item["metadata"] = {}
        items.append(item)
    return {"items": items}


def _get_kb(kb_id: int) -> dict:
    from .management import get_knowledge_base

    return get_knowledge_base(kb_id=kb_id)


def _raise_bad_request(exc: Exception) -> None:
    detail = str(exc)
    if isinstance(exc, sqlite3.IntegrityError):
        detail = "a record with the same unique value already exists or is still referenced"
    translations = {
        "directory not found": "所选目录不存在或尚未同步，请返回重新选择。",
        "knowledge base directory does not exist": "所选知识库目录不存在或没有访问权限。",
        "knowledge base path_prefix is required and must be relative": "请选择一个知识库目录。",
        "slug must use 2-63 lowercase letters, numbers, or hyphens": (
            "URL 标识需为 2–63 位小写字母、数字或连字符。"
        ),
        "a record with the same unique value already exists or is still referenced": (
            "名称或 URL 标识已经存在，或者该配置仍被其他记录使用。"
        ),
    }
    detail = translations.get(detail, detail)
    raise HTTPException(status_code=400, detail=detail) from exc


def _raise_remote_unavailable(exc: RuntimeError) -> None:
    raw_detail = str(exc)
    lowered = raw_detail.casefold()
    if "stored secret cannot be decrypted" in lowered:
        detail = "已保存的访问凭据无法读取，请编辑数据源并重新输入密码。"
    elif "rclone is required" in lowered:
        detail = "服务器尚未安装 rclone，暂时无法读取 SMB、WebDAV 或 SFTP 目录。"
    elif "attempted logon is invalid" in lowered or "logon failure" in lowered:
        detail = "SMB 登录失败，请检查域、用户名和密码。"
    elif "directory not found" in lowered or "object not found" in lowered:
        detail = "远程目录不存在或没有访问权限，请返回重新选择。"
    elif "timed out" in lowered:
        detail = "读取远程目录超时，请检查 NAS 网络连接后重试。"
    else:
        detail = f"读取远程目录失败：{raw_detail}"
    raise HTTPException(status_code=503, detail=detail) from exc


def _raise_api_key_store_unavailable(exc: SecretStoreUnavailable) -> None:
    raise HTTPException(
        status_code=503,
        detail="API 密钥暂时无法安全读取或保存，请检查服务主密钥和加密密钥仓状态。",
    ) from exc
