"""Bearer-token authentication and role checks.

Identity comes ONLY from `settings.tokens` (backend configuration). Request bodies are
`extra="forbid"`, so a caller cannot even send a "role" or "actor" field, and nothing in
the request body or the data being analysed is ever consulted for authorisation.
"""
from __future__ import annotations

import hmac

from fastapi import Depends, Request

from app.config import Identity, Settings


class AuthError(Exception):
    """Raised by the auth dependencies; rendered by main.py as a structured error."""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def resolve_token(settings: Settings, token: str) -> Identity | None:
    """Constant-time comparison against every configured token (no early exit on match)."""
    found = None
    supplied = token.encode("utf-8")
    for configured, identity in settings.tokens.items():
        if hmac.compare_digest(configured.encode("utf-8"), supplied):
            found = identity
    return found


def current_identity(request: Request) -> Identity:
    """FastAPI dependency: `Authorization: Bearer <token>` -> Identity, else 401."""
    header = request.headers.get("authorization", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise AuthError(401, "unauthorized", "Missing or malformed Authorization: Bearer <token> header")
    identity = resolve_token(request.app.state.settings, token.strip())
    if identity is None:
        raise AuthError(401, "unauthorized", "Unknown token")
    return identity


def require_role(role: str):
    """Dependency factory: the authenticated identity must hold `role`, else 403."""

    def _check(identity: Identity = Depends(current_identity)) -> Identity:
        if identity.role != role:
            raise AuthError(403, "forbidden", f"This action requires the '{role}' role; caller is '{identity.role}'")
        return identity

    return _check
