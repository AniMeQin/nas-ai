from __future__ import annotations

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from .auto_sync import auto_sync_service
from .config import settings
from .graph_web import GRAPH_HTML
from .indexer import reindex, search, summary
from .web import INDEX_HTML
from .wiki import coverage_summary, compile_wiki, publish_run, search_wiki, wiki_graph, wiki_summary


app = FastAPI(title="NAS AI Knowledge Index", version="0.4.1")


class SearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=500)
    limit: int = Field(default=8, ge=1, le=30)


class QueryRequest(SearchRequest):
    question: str | None = Field(default=None, max_length=1000)


class WikiSearchRequest(SearchRequest):
    status: str = Field(default="published", pattern="^(published|staged|any)$")


class WikiQueryRequest(WikiSearchRequest):
    question: str | None = Field(default=None, max_length=1000)


@app.on_event("startup")
def start_auto_sync() -> None:
    auto_sync_service.start()


@app.on_event("shutdown")
def stop_auto_sync() -> None:
    auto_sync_service.stop()


def require_token(authorization: str | None = Header(default=None)) -> None:
    if not settings.api_token:
        return
    expected = f"Bearer {settings.api_token}"
    if authorization != expected:
        raise HTTPException(status_code=401, detail="invalid token")


@app.get("/health")
def health() -> dict:
    return {"ok": True, **summary(), "wiki": wiki_summary()}


@app.get("/", response_class=HTMLResponse)
def index_page() -> str:
    return INDEX_HTML


@app.get("/graph", response_class=HTMLResponse)
def graph_page() -> str:
    return GRAPH_HTML


@app.post("/admin/reindex", dependencies=[Depends(require_token)])
def admin_reindex(
    full: bool = False,
    path_prefix: str | None = Query(default=None, max_length=500),
) -> dict:
    try:
        stats = reindex(full=full, path_prefix=path_prefix)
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
