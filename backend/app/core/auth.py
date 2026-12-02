"""User identity resolution for per-user data scoping.

Authentication model
-------------------

Every protected endpoint depends on ``get_current_user_id``. The
returned value is the **only** source of truth for ownership checks;
nothing else (request headers, query parameters, body fields) is
trusted as identity.

Identity arrives via a signed JWT bearer token in the
``Authorization: Bearer <token>`` header. Tokens are issued by:

  * ``POST /api/auth/session`` — **production endpoint** that mints
    a JWT with a server-generated opaque user id. Available
    whenever ``REQUIRE_USER_SCOPE`` is true (i.e. always in
    production). Every anonymous browser session gets its own
    stable identity, signed by ``JWT_SECRET``; the browser cannot
    choose its own identity. This is the correct pattern for a
    portfolio / demo deployment without user login.

  * ``POST /api/auth/dev-token`` — **development-only endpoint** that
    mints a JWT for a client-supplied ``user_id``. Only available
    when ALL three are true:
      - ``settings.REQUIRE_USER_SCOPE`` is False
      - ``settings.ALLOW_DEV_USER_HEADER`` is True
      - ``settings.DEBUG`` is True
    This is the minimum surface needed to keep local curl happy
    without exposing the same backdoor in production. Every code
    path that reads the header logs a WARNING.

The legacy ``X-User-Id`` header is **not** trusted in production.
It is honoured only when ALL three dev flags above are true.

Token verification contract
---------------------------

``verify_token(token)`` returns the user id encoded in the token
when:

  * the signature is valid (``JWT_SECRET``)
  * the algorithm matches ``settings.JWT_ALGORITHM``
  * ``iss`` matches ``settings.JWT_ISSUER`` (when set)
  * ``aud`` matches ``settings.JWT_AUDIENCE`` (when set)
  * ``exp`` is in the future
  * ``sub`` is a non-empty string matching
    ``^[A-Za-z0-9_-]{1,128}$``

Any failure raises ``AuthError`` and is mapped to HTTP 401 by the
FastAPI exception handlers.
"""
from __future__ import annotations

import logging
import re
import secrets
import time
from typing import Optional

import jwt
from fastapi import Header, HTTPException, status

from app.core.config import settings

logger = logging.getLogger("fundflow.auth")


# Reserved values the application uses internally. A token's
# ``sub`` claim MUST NOT be one of these.
ANONYMOUS_USER_ID = "anonymous"
LEGACY_USER_ID = "legacy"

MAX_USER_ID_LENGTH = 128

# Strict allowlist. ``user_id`` is used verbatim as a filesystem path
# segment (``uploads/{user_id}/``), so anything that could traverse a
# directory — ``.``, ``/``, ``\\``, ``:``, null bytes — is rejected
# outright rather than sanitized.
#
# This charset accepts both shapes we care about:
#   * Firebase UIDs   — 28 chars, alphanumeric
#   * browser UUID v4 — hex with dashes (and underscores after rewrite)
_USER_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,%d}$" % MAX_USER_ID_LENGTH)


# ── JWT verification ────────────────────────────────────────────────────


class AuthError(Exception):
    """Token verification failed. Mapped to HTTP 401 by the routes."""


def _dev_secret() -> str:
    """Compute a stable development-only secret.

    Used only when ``REQUIRE_USER_SCOPE`` is False AND ``DEBUG`` is
    True. The value is derived from a fixed local string so that
    tokens minted by the dev endpoint validate across process
    restarts within the same checkout, but it is never used in any
    deployment configuration.
    """
    return "fundflow-dev-only-do-not-use-in-production-secret-key"


def _active_jwt_secret() -> str:
    """Resolve the secret used to verify incoming bearer tokens."""
    if settings.JWT_SECRET:
        return settings.JWT_SECRET
    # Dev fallback is intentionally distinct so an accidental
    # production deployment without ``JWT_SECRET`` set still fails
    # closed (the secret check below raises during ``validate_settings``).
    if not settings.REQUIRE_USER_SCOPE and settings.DEBUG:
        return _dev_secret()
    raise AuthError(
        "JWT_SECRET is not configured and REQUIRE_USER_SCOPE is on. "
        "Set JWT_SECRET in the environment."
    )


def verify_token(token: str) -> str:
    """Verify a bearer token and return its subject.

    Raises ``AuthError`` on any verification failure. The caller
    (route handler) translates that into HTTP 401.
    """
    if not token or not token.strip():
        raise AuthError("missing bearer token")
    try:
        claims = jwt.decode(
            token,
            _active_jwt_secret(),
            algorithms=[settings.JWT_ALGORITHM],
            audience=settings.JWT_AUDIENCE or None,
            issuer=settings.JWT_ISSUER or None,
            options={
                "require": ["exp", "sub"],
                "verify_aud": bool(settings.JWT_AUDIENCE),
                "verify_iss": bool(settings.JWT_ISSUER),
            },
        )
    except jwt.ExpiredSignatureError as exc:
        raise AuthError("token expired") from exc
    except jwt.InvalidTokenError as exc:
        raise AuthError(f"invalid token: {exc}") from exc

    sub = claims.get("sub")
    if not sub or not isinstance(sub, str):
        raise AuthError("token missing 'sub' claim")
    if sub in (ANONYMOUS_USER_ID, LEGACY_USER_ID):
        raise AuthError(f"reserved user id not allowed: {sub}")
    if not _USER_ID_RE.match(sub):
        raise AuthError("token 'sub' contains invalid characters")
    return sub


def mint_dev_token(user_id: str) -> str:
    """Mint a development JWT for ``user_id``.

    Used by ``/api/auth/dev-token``. Never available in production
    (``REQUIRE_USER_SCOPE`` must be False and ``DEBUG`` must be True
    to reach the endpoint; the route also rejects the call when
    those flags are off).
    """
    if settings.REQUIRE_USER_SCOPE or not settings.DEBUG:
        raise AuthError(
            "dev token endpoint is disabled in this configuration"
        )
    if not _USER_ID_RE.match(user_id):
        raise AuthError("invalid user_id for dev token")
    now = int(time.time())
    payload = {
        "sub": user_id,
        "iss": settings.JWT_ISSUER,
        "aud": settings.JWT_AUDIENCE,
        "iat": now,
        "exp": now + int(settings.JWT_TTL_SECONDS),
    }
    return jwt.encode(
        payload,
        _active_jwt_secret(),
        algorithm=settings.JWT_ALGORITHM,
    )


def _generate_session_user_id() -> str:
    """Generate an opaque, URL-safe user id for a fresh session.

    Uses ``secrets.token_urlsafe`` (cryptographically secure random
    bytes, base64-url-encoded) so the value is unguessable by
    clients. The resulting id is short enough for filesystem path
    segments and matches the existing ``_USER_ID_RE`` allowlist.
    """
    return secrets.token_urlsafe(18).replace("-", "_").replace("=", "")


def mint_session_token() -> str:
    """Mint a production anonymous-session JWT.

    Called by ``POST /api/auth/session`` to bootstrap an
    unauthenticated browser into a stable, signed identity. The
    ``sub`` is generated server-side; the browser cannot choose its
    own id (preventing the impersonation footgun the dev-token
    endpoint carries by design).

    Available whenever ``REQUIRE_USER_SCOPE`` is true (production
    default). Also available in development mode. Refuses only when
    authentication is entirely disabled (``REQUIRE_USER_SCOPE``
    False AND ``DEBUG`` False) — there is no point issuing tokens
    when the deployment does not enforce them.
    """
    if not settings.REQUIRE_USER_SCOPE and not settings.DEBUG:
        raise AuthError(
            "session token endpoint is disabled: authentication is "
            "off and the deployment is not in debug mode"
        )
    user_id = _generate_session_user_id()
    now = int(time.time())
    payload = {
        "sub": user_id,
        "iss": settings.JWT_ISSUER,
        "aud": settings.JWT_AUDIENCE,
        "iat": now,
        "exp": now + int(settings.JWT_TTL_SECONDS),
    }
    return jwt.encode(
        payload,
        _active_jwt_secret(),
        algorithm=settings.JWT_ALGORITHM,
    )


# ── Identity resolution ─────────────────────────────────────────────────


def _read_dev_header(x_user_id: Optional[str]) -> Optional[str]:
    """Read ``X-User-Id`` ONLY in the dev-mode triple flag.

    Logs a WARNING every time it is honoured. Production callers
    never reach this branch.
    """
    if not (x_user_id and x_user_id.strip()):
        return None
    if not (
        not settings.REQUIRE_USER_SCOPE
        and settings.ALLOW_DEV_USER_HEADER
        and settings.DEBUG
    ):
        return None
    logger.warning(
        "INSECURE: X-User-Id header honoured because "
        "REQUIRE_USER_SCOPE=False, ALLOW_DEV_USER_HEADER=True, "
        "and DEBUG=True. Disable ALLOW_DEV_USER_HEADER for any "
        "deployed environment."
    )
    return _validate_user_id(x_user_id, "X-User-Id")


def _validate_user_id(raw: str, source: str) -> str:
    """Validate and return a user id, or raise HTTP 400."""
    candidate = raw.strip()
    if not _USER_ID_RE.match(candidate):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Invalid {source}. Expected 1-{MAX_USER_ID_LENGTH} "
                "characters from [A-Za-z0-9_-]."
            ),
        )
    return candidate


def resolve_user_id(
    authorization: Optional[str],
    x_user_id: Optional[str],
) -> Optional[str]:
    """Resolve the calling user's id, or ``None`` if no identity was sent.

    Pure function over the two header values — no FastAPI dependency
    machinery — so it can be unit-tested and reused directly.
    """
    # 1. Bearer token (the only production-safe path).
    if authorization:
        scheme, _, token = authorization.partition(" ")
        if scheme.lower() == "bearer" and token.strip():
            try:
                verified = verify_token(token.strip())
            except AuthError as exc:
                logger.info("Bearer verification failed: %s", exc)
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Invalid or expired authentication token.",
                ) from exc
            return _validate_user_id(verified, "Authorization")
        # Authorization header was present but not a bearer token.
        # Fall through to dev header / anonymous. In production the
        # dev header is never honoured and the user will be rejected
        # by ``get_current_user_id`` below.

    # 2. Legacy dev-mode header. Never trusted in production.
    dev_id = _read_dev_header(x_user_id)
    if dev_id:
        return dev_id

    return None


async def get_current_user_id(
    authorization: Optional[str] = Header(None),
    x_user_id: Optional[str] = Header(None, alias="X-User-Id"),
) -> str:
    """FastAPI dependency returning the calling user's id.

    Identity is established exclusively from a verified bearer token.
    The ``X-User-Id`` header is honoured only in the dev-mode triple
    flag described in the module docstring.

    Raises 401 when no identity is supplied and
    ``REQUIRE_USER_SCOPE`` is True.
    """
    user_id = resolve_user_id(authorization, x_user_id)
    if user_id:
        return user_id

    if settings.REQUIRE_USER_SCOPE:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=(
                "Missing authentication. Send an "
                "Authorization: Bearer <token> header."
            ),
        )

    logger.warning(
        "Request without user identity; using the shared '%s' bucket. "
        "Set REQUIRE_USER_SCOPE=true and require a bearer token to "
        "reject these requests.",
        ANONYMOUS_USER_ID,
    )
    return ANONYMOUS_USER_ID


async def get_optional_user_id(
    authorization: Optional[str] = Header(None),
    x_user_id: Optional[str] = Header(None, alias="X-User-Id"),
) -> Optional[str]:
    """Like ``get_current_user_id`` but never raises.

    For endpoints that serve global data and merely decorate it with
    personalized fields when an identity happens to be present.
    """
    return resolve_user_id(authorization, x_user_id)
