from __future__ import annotations

import hashlib

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from .auth import (
    SessionContext,
    authenticate,
    create_first_admin,
    create_session,
    destroy_session,
    require_csrf,
    require_session,
    users_exist,
)
from .config import settings
from .control_db import audit_event
from .secret_store import secret_store_ready


router = APIRouter(prefix="/auth", tags=["auth"])


class SetupRequest(BaseModel):
    username: str = Field(min_length=3, max_length=64)
    password: str = Field(min_length=12, max_length=256)
    setup_token: str = Field(min_length=1, max_length=512)


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


@router.get("/status")
def auth_status() -> dict:
    return {
        "initialized": users_exist(),
        "setup_token_configured": bool(settings.setup_token),
        "secret_store_ready": secret_store_ready(),
        "cookie_secure": settings.cookie_secure,
    }


@router.post("/setup")
def setup(request: SetupRequest, response: Response) -> dict:
    try:
        user = create_first_admin(request.username, request.password, request.setup_token)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    session_token, csrf_token = create_session(user["id"])
    _set_session_cookie(response, session_token)
    return {"ok": True, "user": user, "csrf_token": csrf_token}


@router.post("/login")
def login(payload: LoginRequest, response: Response, request: Request) -> dict:
    if not users_exist():
        raise HTTPException(status_code=409, detail="system is not initialized")
    client_host = request.client.host if request.client else "unknown"
    client_key = hashlib.sha256(client_host.encode("utf-8")).hexdigest()
    try:
        user = authenticate(payload.username, payload.password, client_key)
    except PermissionError as exc:
        audit_event("anonymous", None, "auth.login", result="locked", metadata={"username": payload.username})
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    if user is None:
        audit_event("anonymous", None, "auth.login", result="failed", metadata={"username": payload.username})
        raise HTTPException(status_code=401, detail="invalid username or password")
    session_token, csrf_token = create_session(user["id"])
    _set_session_cookie(response, session_token)
    audit_event("user", user["id"], "auth.login")
    return {"ok": True, "user": user, "csrf_token": csrf_token}


@router.get("/me")
def me(context: SessionContext = Depends(require_session)) -> dict:
    return {
        "user": {"id": context.user_id, "username": context.username, "role": context.role},
        "csrf_token": context.csrf_token,
    }


@router.post("/logout")
def logout(
    request: Request,
    response: Response,
    context: SessionContext = Depends(require_csrf),
) -> dict:
    token = request.cookies.get(settings.session_cookie_name)
    destroy_session(token)
    response.delete_cookie(settings.session_cookie_name, path="/")
    audit_event("user", context.user_id, "auth.logout")
    return {"ok": True}


def _set_session_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        key=settings.session_cookie_name,
        value=token,
        max_age=max(1, settings.session_ttl_hours) * 3600,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        path="/",
    )
