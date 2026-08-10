from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, Field

from .api_clients import authorize_agent, list_authorized_knowledge_bases
from .control_db import audit_event
from .knowledge import knowledge_graph, knowledge_stats, list_documents, query_context, retrieve


router = APIRouter(prefix="/api/v1", tags=["agent-api"])


class SearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=500)
    limit: int = Field(default=8, ge=1, le=30)


class QueryRequest(SearchRequest):
    question: str | None = Field(default=None, max_length=1000)
    response_mode: Literal["full", "compact"] = "full"
    max_context_chars: int = Field(default=6000, ge=500, le=30_000)


@router.get("/knowledge-bases")
def authorized_knowledge_bases(request: Request) -> dict:
    return {"items": list_authorized_knowledge_bases(request)}


@router.post("/{slug}/search")
def scoped_search(slug: str, payload: SearchRequest, request: Request) -> dict:
    context = authorize_agent(request, slug, "search")
    results = retrieve(context.knowledge_base, payload.query, payload.limit)
    _audit(context.client_id, "agent.search", context.knowledge_base["id"], len(results))
    return {
        "knowledge_base": {
            "slug": context.knowledge_base["slug"],
            "name": context.knowledge_base["name"],
        },
        "query": payload.query,
        "results": results,
    }


@router.post("/{slug}/query")
def scoped_query(slug: str, payload: QueryRequest, request: Request) -> dict:
    context = authorize_agent(request, slug, "query")
    result = query_context(
        context.knowledge_base,
        payload.query,
        question=payload.question,
        limit=payload.limit,
        response_mode=payload.response_mode,
        max_context_chars=payload.max_context_chars,
    )
    _audit(context.client_id, "agent.query", context.knowledge_base["id"], len(result["results"]))
    return result


@router.get("/{slug}/graph")
def scoped_graph(
    slug: str,
    request: Request,
    max_pages: int = Query(default=80, ge=1, le=200),
    max_topics: int = Query(default=60, ge=1, le=120),
) -> dict:
    context = authorize_agent(request, slug, "graph")
    result = knowledge_graph(context.knowledge_base, max_pages=max_pages, max_topics=max_topics)
    _audit(context.client_id, "agent.graph", context.knowledge_base["id"], len(result["nodes"]))
    return result


@router.get("/{slug}/documents")
def scoped_documents(
    slug: str,
    request: Request,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=100),
    query: str | None = Query(default=None, max_length=200),
) -> dict:
    context = authorize_agent(request, slug, "status")
    result = list_documents(
        context.knowledge_base,
        page=page,
        page_size=page_size,
        query=query,
    )
    _audit(context.client_id, "agent.documents", context.knowledge_base["id"], len(result["items"]))
    return result


@router.get("/{slug}/status")
def scoped_status(slug: str, request: Request) -> dict:
    context = authorize_agent(request, slug, "status")
    result = knowledge_stats(context.knowledge_base)
    _audit(context.client_id, "agent.status", context.knowledge_base["id"], None)
    return result


def _audit(client_id: int, action: str, kb_id: int, result_count: int | None) -> None:
    metadata = {"result_count": result_count} if result_count is not None else {}
    audit_event(
        "api_client",
        client_id,
        action,
        target_type="knowledge_base",
        target_id=kb_id,
        metadata=metadata,
    )
