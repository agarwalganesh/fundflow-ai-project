"""Authentication endpoints.

Two endpoints are exposed:

1. ``POST /api/auth/session`` — **production endpoint** that
   bootstraps an anonymous browser session by minting a JWT whose
   ``sub`` is a server-generated opaque user id. The browser cannot
   choose its own identity. This is the production-compatible
   token source for portfolio / demo deployments without a user
   login. Available whenever ``REQUIRE_USER_SCOPE`` is true
   (production default). Also available in dev mode.

2. ``POST /api/auth/dev-token`` — **development-only endpoint** that
   mints a JWT for a client-supplied ``user_id``. Used by local
   tooling (curl, scripted tests). Gated behind three dev flags
   (``REQUIRE_USER_SCOPE=False``, ``ALLOW_DEV_USER_HEADER=True``,
   ``DEBUG=True``). Returns 404 in production.

Token format
------------

```json
{
  "sub": "<user_id>",
  "iss": "<settings.JWT_ISSUER>",
  "aud": "<settings.JWT_AUDIENCE>",
  "iat": <unix epoch seconds>,
  "exp": <unix epoch seconds>
}
```

The HMAC signature is verified by ``app.core.auth.verify_token`` on
every protected request.
"""
from __future__ import annotations

from typing import Any, Dict

from fastapi import APIRouter, Body, HTTPException, status
from pydantic import BaseModel, Field

from app.core.auth import AuthError, mint_dev_token, mint_session_token
from app.core.config import settings
from app.core.logging import logger

router = APIRouter()


class SessionResponse(BaseModel):
    """Response from ``POST /api/auth/session``."""

    access_token: str
    token_type: str = "Bearer"
    user_id: str


class DevTokenRequest(BaseModel):
    """Request body for ``POST /api/auth/dev-token``."""

    user_id: str = Field(  # type: ignore[assignment]
        ...,
        min_length=1,
        max_length=128,
        description="Opaque user identifier to embed in the token",
    )


class DevTokenResponse(BaseModel):
    """Response from ``POST /api/auth/dev-token``."""

    access_token: str
    token_type: str = "Bearer"
    user_id: str


def _dev_mode() -> bool:
    return (
        not settings.REQUIRE_USER_SCOPE
        and settings.DEBUG
        and settings.ALLOW_DEV_USER_HEADER
    )


@router.post(
    "/session",
    response_model=SessionResponse,
    status_code=status.HTTP_200_OK,
    summary="Mint an anonymous browser session token",
    description=(
        "Mints a JWT whose ``sub`` is a server-generated opaque user "
        "id. The browser cannot choose its own identity. Available "
        "in production and in development. The minted token is "
        "signed by the backend's ``JWT_SECRET`` and accepted as "
        "``Authorization: Bearer <token>`` on every protected "
        "endpoint."
    ),
)
async def session_token() -> Dict[str, Any]:
    """Mint a production anonymous-session token.

    The server generates the user id so the browser cannot
    impersonate a chosen target. The token has the same TTL as the
    dev-token (``settings.JWT_TTL_SECONDS``, default 24 h) and is
    validated by ``verify_token`` on every protected endpoint.
    """
    try:
        token = mint_session_token()
    except AuthError as exc:
        logger.warning("session-token mint rejected: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    # Re-decode the just-issued token to surface the server-chosen
    # ``user_id`` to the browser. The token is opaque to the client
    # in practice (the browser stores it verbatim and replays it);
    # the response only echoes the id so the UI can show a stable
    # session label if it ever wants to.
    import jwt as _jwt

    claims = _jwt.decode(
        token,
        options={"verify_signature": False},
    )
    return {
        "access_token": token,
        "token_type": "Bearer",
        "user_id": claims["sub"],
    }


@router.post(
    "/dev-token",
    response_model=DevTokenResponse,
    status_code=status.HTTP_200_OK,
    summary="Mint a development bearer token",
    description=(
        "Returns 404 outside local development. Used by scripted "
        "tests and local curl where the caller supplies an explicit "
        "user id. The production frontend must use ``/api/auth/session``."
    ),
)
async def dev_token(payload: DevTokenRequest = Body(...)) -> Dict[str, Any]:
    """Mint a dev bearer token for ``payload.user_id``.

    Refuses the request unless the application is explicitly
    configured for dev-mode header auth (``ALLOW_DEV_USER_HEADER``,
    ``DEBUG``, ``REQUIRE_USER_SCOPE=False``). The check is
    duplicated server-side here so the endpoint itself stays
    fail-closed even if the router is registered in error.
    """
    if not _dev_mode():
        # Don't reveal the endpoint exists in production. 404 is
        # indistinguishable from "no such route".
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Not found",
        )
    try:
        token = mint_dev_token(payload.user_id)
    except AuthError as exc:
        logger.warning("dev-token mint rejected: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    return {
        "access_token": token,
        "token_type": "Bearer",
        "user_id": payload.user_id,
    }
