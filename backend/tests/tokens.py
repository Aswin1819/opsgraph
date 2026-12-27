"""Locally signed access tokens, so the tests run the real token checks (signature, issuer,
audience, expiry, role) without an identity provider.

A throwaway RSA key is made once per test run. `key_for` stands in for the JWKS lookup, and
`token()` mints what Keycloak issues for the demo users in deploy/keycloak/realm-opsgraph.json.
"""

from __future__ import annotations

import time
import uuid

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from opsgraph.config import get_settings

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)  # someone else's key


def key_for(token: str, _settings):
    return KEY.public_key()


def token(username: str, realm_roles: list[str], key=KEY, **claims) -> str:
    s = get_settings()
    now = int(time.time())
    body = {
        "iss": s.oidc_issuer,
        "aud": [s.oidc_audience, "account"],
        "sub": str(uuid.uuid5(uuid.NAMESPACE_URL, username)),
        "iat": now,
        "exp": now + 900,
        "preferred_username": username,
        "name": username.title(),
        # Keycloak adds its own default roles; OpsGraph must ignore them
        "realm_access": {"roles": [*realm_roles, "offline_access", "default-roles-opsgraph"]},
        **claims,
    }
    return jwt.encode(body, key, "RS256", headers={"kid": "test"})


def bearer(tok: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {tok}"}


def who(*roles: str, name: str | None = None, **claims) -> dict[str, str]:
    """Headers for a signed-in user holding these OpsGraph roles."""
    return bearer(token(name or f"{'-'.join(roles) or 'norole'}.demo", list(roles), **claims))
