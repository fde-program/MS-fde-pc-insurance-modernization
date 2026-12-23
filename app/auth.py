from __future__ import annotations

import hashlib
import hmac

from fastapi import HTTPException, Request, status

from app.config import SESSION_COOKIE
from app.domain import Actor, Permission, Role, can

COOKIE_NAME = SESSION_COOKIE  # the normal application's cookie


def csrf_token(secret: str, actor_id: str) -> str:
    return hmac.new(secret.encode(), actor_id.encode(), hashlib.sha256).hexdigest()


def verify_csrf(secret: str, actor_id: str, supplied: str) -> None:
    expected = csrf_token(secret, actor_id)
    if not supplied or not hmac.compare_digest(expected, supplied):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid form token.")


def actor_from_row(row: object | None) -> Actor | None:
    if row is None:
        return None
    return Actor(id=row["id"], name=row["name"], role=Role(row["role"]), title=row["title"])


def session_actor_id(request: Request) -> str | None:
    """The actor ID in this application's own session cookie (Settings.session_cookie)."""
    return request.cookies.get(request.app.state.settings.session_cookie)


def current_actor(request: Request) -> Actor | None:
    actor_id = session_actor_id(request)
    if not actor_id:
        return None
    return request.app.state.repositories.get_actor(actor_id)


def require_actor(request: Request) -> Actor:
    actor = current_actor(request)
    if actor is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Choose a local role.")
    return actor


def require_permission(request: Request, permission: Permission) -> Actor:
    actor = require_actor(request)
    if not can(actor.role, permission):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"{actor.title} cannot perform this action.",
        )
    return actor
