"""Who is asking: OIDC access tokens, checked on every API call except /api/health.

The web app signs in with Authorization Code + PKCE (web/lib/oidc.ts) and sends the access token
as `Authorization: Bearer ...`. Here we check it: the signature against the identity provider's
published keys (JWKS), the issuer, the audience (`opsgraph-api`) and the expiry. The person and
their roles come only from the token. Nothing else the browser sends can change who is acting,
and there is no setting that turns the check off (DECISIONS.md D27).

Roles are Keycloak realm roles (with Okta or Entra ID: groups mapped to the same names). An account
may hold several; it gets everything any of them allows.

    analyst        browse, ask questions in plain English, screen vendors
    data_engineer  browse, run the pipelines
    admin          everything
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache

import jwt
from fastapi import HTTPException, Request

from .config import Settings, get_settings

log = logging.getLogger(__name__)

ROLES = ("analyst", "data_engineer", "admin")
PERMISSIONS: dict[str, frozenset[str]] = {
    "browse": frozenset(ROLES),
    "ask": frozenset({"analyst", "admin"}),
    "screen": frozenset({"analyst", "admin"}),
    "run_pipelines": frozenset({"data_engineer", "admin"}),
}
WHAT = {
    "browse": "see OpsGraph data",
    "ask": "ask questions",
    "screen": "screen vendors",
    "run_pipelines": "run the pipelines",
}


@dataclass(frozen=True)
class User:
    """The person acting, as proven by their access token."""

    id: str  # the identity provider's username; written to ops.audit_event
    name: str
    roles: tuple[str, ...]

    def can(self, permission: str) -> bool:
        return any(r in PERMISSIONS[permission] for r in self.roles)

    @property
    def permissions(self) -> list[str]:
        return [p for p in PERMISSIONS if self.can(p)]


@lru_cache
def _jwks_client(url: str) -> jwt.PyJWKClient:
    return jwt.PyJWKClient(url, cache_keys=True, lifespan=300)


def jwks_key(token: str, settings: Settings):
    url = settings.oidc_jwks_url or f"{settings.oidc_issuer.rstrip('/')}/protocol/openid-connect/certs"
    return _jwks_client(url).get_signing_key_from_jwt(token).key


def verify_token(token: str, settings: Settings, key_for: Callable = jwks_key) -> dict:
    try:
        return jwt.decode(
            token,
            key_for(token, settings),
            algorithms=["RS256"],  # never "none", never HS256 with a public key
            audience=settings.oidc_audience,
            issuer=settings.oidc_issuer,
            options={"require": ["exp", "iat", "iss", "sub", "aud"]},
            leeway=30,
        )
    except jwt.ExpiredSignatureError as e:
        raise HTTPException(401, "your sign-in has expired: sign in again") from e
    except jwt.PyJWTError as e:
        log.info("token rejected: %s", e)
        raise HTTPException(401, "invalid access token") from e
    except Exception as e:  # the identity provider's keys could not be fetched
        log.warning("token verification failed: %s", type(e).__name__)
        raise HTTPException(401, "could not verify the access token") from e


def user_from_claims(claims: dict) -> User:
    realm_roles = (claims.get("realm_access") or {}).get("roles", [])
    roles = tuple(r for r in ROLES if r in realm_roles)
    if not roles:
        raise HTTPException(403, f"your account has no OpsGraph role ({', '.join(ROLES)}); ask your administrator")
    username = claims.get("preferred_username") or claims["sub"]
    return User(id=str(username)[:128], name=str(claims.get("name") or username)[:128], roles=roles)


def current_user(request: Request) -> User:
    header = request.headers.get("Authorization", "")
    if not header.lower().startswith("bearer "):
        raise HTTPException(401, "sign in first: no access token was sent")
    key_for = getattr(request.app.state, "key_for", jwks_key)
    return user_from_claims(verify_token(header[7:].strip(), get_settings(), key_for))


def require(permission: str) -> Callable[[Request], User]:
    """FastAPI dependency: the signed-in user, if one of their roles allows `permission`."""

    def dep(request: Request) -> User:
        user = current_user(request)
        if not user.can(permission):
            allowed = " or ".join(sorted(PERMISSIONS[permission]))
            raise HTTPException(403, f"your role cannot {WHAT[permission]}: it needs {allowed}")
        return user

    return dep
