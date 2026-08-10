from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .admin_api import router as admin_console_router
from .agent_api import router as agent_router
from .auto_sync import auto_sync_service
from .auth_api import router as auth_router
from .config import settings
from .control_db import connect_control
from .graph_web import GRAPH_HTML
from .indexer import reindex, search, summary
from .skill_api import router as skill_router
from .sync_jobs import managed_sync_scheduler
from .web import INDEX_HTML
from .wiki import (
    compile_wiki,
    coverage_summary,
    publish_run,
    recover_incomplete_publications,
    search_wiki,
    wiki_graph,
    wiki_summary,
)


logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    with connect_control():
        pass
    for recovery in recover_incomplete_publications():
        if recovery["status"] == "error":
            logger.error(
                "wiki publish recovery failed for run %s: %s",
                recovery["run_id"],
                recovery["error"],
            )
        else:
            logger.warning(
                "wiki publish recovery completed for run %s: %s",
                recovery["run_id"],
                recovery["status"],
            )
    auto_sync_service.start()
    managed_sync_scheduler.start()
    try:
        yield
    finally:
        auto_sync_service.stop()
        managed_sync_scheduler.stop()


app = FastAPI(
    title="NAS AI Knowledge Index",
    version="0.6.0",
    lifespan=lifespan,
    docs_url="/docs" if settings.docs_enabled else None,
    redoc_url="/redoc" if settings.docs_enabled else None,
    openapi_url="/openapi.json" if settings.docs_enabled else None,
)
STATIC_ROOT = Path(__file__).parent / "static"
app.mount("/assets", StaticFiles(directory=STATIC_ROOT), name="assets")
app.include_router(auth_router)
app.include_router(admin_console_router)
app.include_router(agent_router)
app.include_router(skill_router)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    if request.url.path.startswith(("/auth/", "/admin/", "/api/v1/", "/wiki/")) or request.url.path in {
        "/login",
        "/admin",
        "/health",
        "/search",
        "/query",
    }:
        response.headers["Cache-Control"] = "no-store"
        response.headers["Vary"] = "Cookie, Authorization"
    if request.url.path in {"/login", "/admin"}:
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; connect-src 'self'; img-src 'self' data:; "
            "style-src 'self'; script-src 'self'; frame-ancestors 'none'; "
            "base-uri 'none'; form-action 'self'"
        )
    return response


class SearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=500)
    limit: int = Field(default=8, ge=1, le=30)


class QueryRequest(SearchRequest):
    question: str | None = Field(default=None, max_length=1000)


class WikiSearchRequest(SearchRequest):
    status: str = Field(default="published", pattern="^(published|staged|any)$")


class WikiQueryRequest(WikiSearchRequest):
    question: str | None = Field(default=None, max_length=1000)


def require_token(authorization: str | None = Header(default=None)) -> None:
    if not settings.api_token:
        raise HTTPException(status_code=503, detail="legacy API token is not configured")
    expected = f"Bearer {settings.api_token}"
    if authorization != expected:
        raise HTTPException(status_code=401, detail="invalid token")


@app.get("/health")
def health(authorization: str | None = Header(default=None)) -> dict:
    index_data = summary()
    wiki_data = wiki_summary()
    expected = f"Bearer {settings.api_token}" if settings.api_token else None
    if not expected or authorization != expected:
        for key in ("source_root", "wiki_root", "index_db"):
            index_data.pop(key, None)
        for key in ("wiki_root", "schema_root"):
            wiki_data.pop(key, None)
    return {
        "ok": True,
        **index_data,
        "wiki": wiki_data,
        "managed_sync": managed_sync_scheduler.status(),
    }


@app.get("/", include_in_schema=False)
def root_page() -> RedirectResponse:
    return RedirectResponse(url="/admin", status_code=303)


@app.get("/login", include_in_schema=False)
def login_page() -> FileResponse:
    return FileResponse(STATIC_ROOT / "login.html")


@app.get("/admin", include_in_schema=False)
def admin_page() -> FileResponse:
    return FileResponse(STATIC_ROOT / "admin.html")


@app.get("/legacy", response_class=HTMLResponse, include_in_schema=False)
def legacy_page() -> str:
    if not settings.legacy_ui_enabled:
        raise HTTPException(status_code=404, detail="legacy UI is disabled")
    return INDEX_HTML


@app.get("/graph", response_class=HTMLResponse, include_in_schema=False)
def graph_page() -> str:
    if not settings.legacy_ui_enabled:
        raise HTTPException(status_code=404, detail="legacy UI is disabled")
    return GRAPH_HTML


@app.post("/admin/reindex", dependencies=[Depends(require_token)])
def admin_reindex(
    full: bool = False,
    retry_failed: bool = False,
    path_prefix: str | None = Query(default=None, max_length=500),
) -> dict:
    try:
        stats = reindex(
            full=full,
            path_prefix=path_prefix,
            retry_failed=retry_failed,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "path_prefix": path_prefix, **stats.__dict__, **summary()}


@app.post("/search", dependencies=[Depends(require_token)])
def search_notes(request: SearchRequest) -> dict:
    return {"query": request.query, "results": search(request.query, request.limit)}


@app.post("/query", dependencies=[Depends(require_token)])
def query_context(request: QueryRequest) -> dict:
    question = request.question or request.query
    results = search(request.query, request.limit)
    context = "\n\n".join(
        f"[source: {item['path']}#{item['chunk_no']}]\n{item['content']}"
        for item in results
    )
    return {
        "question": question,
        "results": results,
        "context": context,
        "instruction": "Use the context as retrieved source material. Cite source paths in the answer.",
    }


@app.post("/admin/compile", dependencies=[Depends(require_token)])
def admin_compile(
    path_prefix: str | None = Query(default=None, max_length=500),
    full: bool = False,
    reindex_first: bool = True,
    publish: bool = False,
    max_files: int = Query(default=settings.compile_max_files, ge=1, le=200),
) -> dict:
    try:
        index_stats = reindex(full=full, path_prefix=path_prefix) if reindex_first else None
        compile_stats = compile_wiki(path_prefix=path_prefix, max_files=max_files, publish=publish)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "ok": True,
        "index": index_stats.__dict__ if index_stats else None,
        "compile": compile_stats.__dict__,
        "wiki": wiki_summary(),
    }


@app.get("/admin/coverage", dependencies=[Depends(require_token)])
def admin_coverage() -> dict:
    return coverage_summary()


@app.get("/admin/auto/status", dependencies=[Depends(require_token)])
def admin_auto_status() -> dict:
    return auto_sync_service.status()


@app.post("/admin/auto/run", dependencies=[Depends(require_token)])
def admin_auto_run(full: bool = False) -> dict:
    return auto_sync_service.trigger(full=full)


@app.post("/admin/wiki/publish", dependencies=[Depends(require_token)])
def admin_publish(run_id: str = Query(..., min_length=1, max_length=40)) -> dict:
    try:
        result = publish_run(run_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, **result, "wiki": wiki_summary()}


@app.post("/wiki/search", dependencies=[Depends(require_token)])
def search_wiki_pages(request: WikiSearchRequest) -> dict:
    try:
        results = search_wiki(request.query, request.limit, status=request.status)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"query": request.query, "status": request.status, "results": results}


@app.post("/wiki/query", dependencies=[Depends(require_token)])
def query_wiki_context(request: WikiQueryRequest) -> dict:
    question = request.question or request.query
    try:
        results = search_wiki(request.query, request.limit, status=request.status)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    context = "\n\n".join(
        f"[wiki: {item['path']} | source: {item.get('source_path') or 'generated'}]\n{item['content']}"
        for item in results
    )
    return {
        "question": question,
        "results": results,
        "context": context,
        "instruction": (
            "Use the compiled wiki context first. Cite wiki page paths and original source_path values. "
            "If the wiki context is insufficient, ask for a narrower NAS path_prefix to compile."
        ),
    }


@app.get("/wiki/graph", dependencies=[Depends(require_token)])
def wiki_graph_data(
    status: str = Query(default="published", pattern="^(published|staged|any)$"),
    path_prefix: str | None = Query(default=None, max_length=500),
    max_pages: int = Query(default=80, ge=1, le=200),
    max_topics: int = Query(default=60, ge=1, le=120),
) -> dict:
    try:
        return wiki_graph(
            status=status,
            path_prefix=path_prefix,
            max_pages=max_pages,
            max_topics=max_topics,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
