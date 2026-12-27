"""Optional Amazon Cognito JWT guard for the Lane B Operator API.

Cognito handles identity only. Privacy and recovery decisions stay in the
server-side modules and never depend on the caller's token.

Set ``AUTH_REQUIRED=true`` to protect every ``/api/*`` route. ``/health``
stays open for uptime checks. When auth is enabled, set:

* ``COGNITO_REGION`` (for example ``ap-south-1``)
* ``COGNITO_USER_POOL_ID``
* ``COGNITO_CLIENT_ID``

Default is ``AUTH_REQUIRED=false`` so local tests and offline demos keep
working without Cognito.
"""

from __future__ import annotations

import os
from functools import lru_cache
from typing import Any

from fastapi import HTTPException, Request

TRUE_VALUES = {"1", "true", "yes", "on"}
JWKS_CACHE_SECONDS = 3600


def auth_required() -> bool:
    return os.environ.get("AUTH_REQUIRED", "false").strip().lower() in TRUE_VALUES


def _cognito_settings() -> tuple[str, str, str]:
    region = os.environ.get("COGNITO_REGION", "").strip()
    pool_id = os.environ.get("COGNITO_USER_POOL_ID", "").strip()
    client_id = os.environ.get("COGNITO_CLIENT_ID", "").strip()
    return region, pool_id, client_id


@lru_cache(maxsize=8)
def _jwks_client(region: str, pool_id: str) -> Any:
    import jwt

    issuer = f"https://cognito-idp.{region}.amazonaws.com/{pool_id}"
    return jwt.PyJWKClient(
        issuer + "/.well-known/jwks.json",
        cache_jwk_set=True,
        lifespan=JWKS_CACHE_SECONDS,
    )


def verify_cognito_token(
    token: str, region: str, pool_id: str, client_id: str
) -> dict[str, Any]:
    """Validate a Cognito ID or access token and return its claims."""
    import jwt

    issuer = f"https://cognito-idp.{region}.amazonaws.com/{pool_id}"
    signing_key = _jwks_client(region, pool_id).get_signing_key_from_jwt(token)
    claims = jwt.decode(
        token,
        signing_key.key,
        algorithms=["RS256"],
        issuer=issuer,
        options={"verify_aud": False, "require": ["exp", "iss", "token_use"]},
    )
    token_use = claims.get("token_use")
    if token_use == "id":
        if client_id and claims.get("aud") != client_id:
            raise jwt.InvalidTokenError("Token audience does not match COGNITO_CLIENT_ID")
    elif token_use == "access":
        if client_id and claims.get("client_id") != client_id:
            raise jwt.InvalidTokenError("Token client_id does not match COGNITO_CLIENT_ID")
    else:
        raise jwt.InvalidTokenError("Unsupported token_use")
    return claims


def _bearer_token(request: Request) -> str:
    header = request.headers.get("authorization", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise HTTPException(
            status_code=401,
            detail="Missing or invalid Authorization bearer token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return token.strip()


def require_auth(request: Request) -> dict[str, Any] | None:
    """FastAPI dependency. Returns claims when auth is on, else ``None``."""
    if not auth_required():
        return None
    region, pool_id, client_id = _cognito_settings()
    if not (region and pool_id and client_id):
        raise HTTPException(
            status_code=503,
            detail="Cognito auth is required but COGNITO_REGION, COGNITO_USER_POOL_ID or COGNITO_CLIENT_ID is not set",
        )
    token = _bearer_token(request)
    try:
        import jwt  # noqa: F401
    except Exception:
        raise HTTPException(status_code=503, detail="PyJWT is not installed") from None
    try:
        return verify_cognito_token(token, region, pool_id, client_id)
    except Exception:
        raise HTTPException(
            status_code=401,
            detail="Invalid or expired token",
            headers={"WWW-Authenticate": "Bearer"},
        ) from None
