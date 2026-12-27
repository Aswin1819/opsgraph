"""DEV-ONLY OpenID Connect provider that mimics Keycloak's URL layout (port 8302).

Why it exists: the real identity provider is Keycloak in docker compose (and the
customer's Okta or Entra ID in production). On a machine without Docker we still want
the *real* sign-in path: Authorization Code + PKCE, RS256 tokens, JWKS verification.
So this small provider reads the same realm export Keycloak imports
(deploy/keycloak/realm-opsgraph.json) and serves the same endpoints:

    /realms/opsgraph/.well-known/openid-configuration
    /realms/opsgraph/protocol/openid-connect/{auth,token,certs,logout}

The API cannot tell the difference: it only speaks standard OIDC. Never deploy this.

    cd backend && uvicorn devidp.app:app --port 8302
"""

from __future__ import annotations

import base64
import hashlib
import html
import json
import os
import secrets
import time
import uuid
from pathlib import Path
from urllib.parse import urlencode

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

ROOT = Path(__file__).resolve().parents[2]
REALM_FILE = Path(os.getenv("DEVIDP_REALM_FILE", ROOT / "deploy" / "keycloak" / "realm-opsgraph.json"))
KEY_FILE = Path(os.getenv("DEVIDP_KEY_FILE", ROOT / "data" / "devidp-key.pem"))  # git-ignored
PUBLIC_URL = os.getenv("DEVIDP_PUBLIC_URL", "http://localhost:8302").rstrip("/")
WEB_ORIGIN = os.getenv("DEVIDP_WEB_ORIGIN", "http://localhost:3102")
AUDIENCE = "opsgraph-api"

realm = json.loads(REALM_FILE.read_text("utf-8"))
REALM = realm["realm"]
ISSUER = f"{PUBLIC_URL}/realms/{REALM}"
CLIENTS = {c["clientId"]: c for c in realm["clients"]}
USERS = {u["username"]: u for u in realm["users"]}
LIFESPAN = realm.get("accessTokenLifespan", 900)


def _load_key() -> rsa.RSAPrivateKey:
    if KEY_FILE.exists():
        return serialization.load_pem_private_key(KEY_FILE.read_bytes(), password=None)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    KEY_FILE.parent.mkdir(parents=True, exist_ok=True)
    KEY_FILE.write_bytes(
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    return key


KEY = _load_key()
KID = hashlib.sha256(
    KEY.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
).hexdigest()[:16]
CODES: dict[str, dict] = {}  # authorization code -> request, single use, 60 s

app = FastAPI(title="OpsGraph DEV identity provider (Keycloak-compatible)")
app.add_middleware(CORSMiddleware, allow_origins=[WEB_ORIGIN], allow_methods=["GET", "POST"], allow_headers=["*"])
P = f"/realms/{REALM}/protocol/openid-connect"


def _b64(n: int) -> str:
    return base64.urlsafe_b64encode(n.to_bytes((n.bit_length() + 7) // 8, "big")).rstrip(b"=").decode()


@app.get(f"/realms/{REALM}/.well-known/openid-configuration")
def discovery():
    return {
        "issuer": ISSUER,
        "authorization_endpoint": f"{ISSUER}/protocol/openid-connect/auth",
        "token_endpoint": f"{ISSUER}/protocol/openid-connect/token",
        "jwks_uri": f"{ISSUER}/protocol/openid-connect/certs",
        "end_session_endpoint": f"{ISSUER}/protocol/openid-connect/logout",
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code", "password"],
        "code_challenge_methods_supported": ["S256"],
        "id_token_signing_alg_values_supported": ["RS256"],
        "scopes_supported": ["openid", "profile", "email"],
    }


@app.get(f"{P}/certs")
def certs():
    pub = KEY.public_key().public_numbers()
    return {"keys": [{"kty": "RSA", "use": "sig", "alg": "RS256", "kid": KID, "n": _b64(pub.n), "e": _b64(pub.e)}]}


def _check_client(client_id: str, redirect_uri: str) -> dict:
    c = CLIENTS.get(client_id)
    if not c or not c.get("standardFlowEnabled", True) or redirect_uri not in c.get("redirectUris", []):
        raise HTTPException(400, "invalid client_id or redirect_uri")
    return c


def _password_ok(username: str, password: str) -> dict | None:
    user = USERS.get(username)
    if user and user.get("enabled", True):
        for c in user.get("credentials", []):
            if c["type"] == "password" and secrets.compare_digest(c["value"], password):
                return user
    return None


LOGIN_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Sign in · OpsGraph</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>body{{font-family:system-ui,sans-serif;background:#f1f5f9;display:grid;place-items:center;min-height:100vh;margin:0}}
form{{background:#fff;padding:32px;border-radius:12px;box-shadow:0 2px 12px #0002;width:min(340px,90vw)}}
label{{display:block;font-size:14px;color:#334155}}
input{{width:100%;padding:10px;margin:6px 0 14px;border:1px solid #94a3b8;border-radius:6px;
box-sizing:border-box;font-size:15px}}
button{{width:100%;padding:11px;background:#4f46e5;color:#fff;border:0;border-radius:6px;
font-weight:600;font-size:15px}} .dev{{font-size:12px;color:#9f1239;margin-bottom:12px}}
.err{{color:#b91c1c;min-height:1em}} p{{font-size:12px;color:#475569}}</style></head>
<body><form method="post"><h2>Sign in to {realm}</h2>
<div class="dev">DEV identity provider (Keycloak-compatible). Local development only.</div>
<div class="err" role="alert">{error}</div>
<label>Username<input name="username" id="username" autocomplete="username" autofocus></label>
<label>Password<input name="password" id="password" type="password" autocomplete="current-password"></label>
{hidden}<button type="submit" id="kc-login">Sign in</button>
<p>Demo users (deploy/keycloak/realm-opsgraph.json, password &lt;name&gt;-dev-pw): ana (analyst), devon (data engineer), adam (admin).</p>
</form></body></html>"""

AUTH_PARAMS = ("client_id", "redirect_uri", "response_type", "scope", "state", "nonce", "code_challenge",
               "code_challenge_method")  # fmt: skip


def _hidden(params: dict) -> str:
    return "".join(f'<input type="hidden" name="{html.escape(k)}" value="{html.escape(v)}">' for k, v in params.items())


@app.get(f"{P}/auth", response_class=HTMLResponse)
def auth_page(request: Request):
    q = dict(request.query_params)
    _check_client(q.get("client_id", ""), q.get("redirect_uri", ""))
    if q.get("response_type") != "code" or q.get("code_challenge_method") != "S256" or not q.get("code_challenge"):
        raise HTTPException(400, "only response_type=code with PKCE S256 is supported")
    name = html.escape(realm.get("displayName", REALM))
    return LOGIN_PAGE.format(realm=name, error="", hidden=_hidden({k: q[k] for k in AUTH_PARAMS if k in q}))


@app.post(f"{P}/auth")
async def auth_submit(request: Request):
    form = dict(await request.form())
    params = {k: str(form[k]) for k in AUTH_PARAMS if k in form}
    _check_client(params.get("client_id", ""), params.get("redirect_uri", ""))
    user = _password_ok(str(form.get("username", "")), str(form.get("password", "")))
    if not user:
        page = LOGIN_PAGE.format(
            realm=html.escape(REALM), error="Invalid username or password.", hidden=_hidden(params)
        )
        return HTMLResponse(page, 401)
    code = secrets.token_urlsafe(24)
    CODES[code] = {**params, "username": user["username"], "exp": time.time() + 60}
    query = urlencode({"code": code, "state": params.get("state", ""), "session_state": uuid.uuid4().hex})
    return RedirectResponse(f"{params['redirect_uri']}?{query}", 302)


def _tokens(username: str, client_id: str, nonce: str | None = None) -> dict:
    u = USERS[username]
    now = int(time.time())
    base = {
        "iss": ISSUER,
        "sub": str(uuid.uuid5(uuid.NAMESPACE_URL, f"{REALM}/{username}")),
        "iat": now,
        "exp": now + LIFESPAN,
        "azp": client_id,
        "preferred_username": username,
        "name": f"{u.get('firstName', '')} {u.get('lastName', '')}".strip(),
        "email": u.get("email"),
    }
    access = {**base, "aud": [AUDIENCE, "account"], "typ": "Bearer", "scope": "openid profile email",
              "realm_access": {"roles": u.get("realmRoles", [])}, "jti": uuid.uuid4().hex}  # fmt: skip
    idt = {**base, "aud": client_id, "typ": "ID", **({"nonce": nonce} if nonce else {})}
    h = {"kid": KID}
    return {
        "access_token": jwt.encode(access, KEY, "RS256", headers=h),
        "id_token": jwt.encode(idt, KEY, "RS256", headers=h),
        "token_type": "Bearer",
        "expires_in": LIFESPAN,
        "scope": "openid profile email",
    }


def _error(desc: str, status: int = 400) -> JSONResponse:
    return JSONResponse({"error": "invalid_grant", "error_description": desc}, status)


@app.post(f"{P}/token")
async def token(request: Request):
    form = {k: str(v) for k, v in (await request.form()).items()}
    grant, client_id = form.get("grant_type"), form.get("client_id", "")
    if grant == "password":
        # Only clients that allow it (the dev-only scripts client), as in Keycloak.
        if not CLIENTS.get(client_id, {}).get("directAccessGrantsEnabled"):
            return JSONResponse({"error": "unauthorized_client"}, 400)
        user = _password_ok(form.get("username", ""), form.get("password", ""))
        return _tokens(user["username"], client_id) if user else _error("Invalid user credentials", 401)
    if grant != "authorization_code":
        return JSONResponse({"error": "unsupported_grant_type"}, 400)
    entry = CODES.pop(form.get("code", ""), None)  # single use
    if not entry or entry["exp"] < time.time():
        return _error("invalid or expired code")
    if entry["client_id"] != client_id or entry["redirect_uri"] != form.get("redirect_uri"):
        return _error("client or redirect_uri mismatch")
    digest = hashlib.sha256(form.get("code_verifier", "").encode()).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
    if not secrets.compare_digest(challenge, entry["code_challenge"]):
        return _error("PKCE verification failed")
    return _tokens(entry["username"], client_id, entry.get("nonce"))


@app.get(f"{P}/logout")
def logout(post_logout_redirect_uri: str | None = None):
    allowed = post_logout_redirect_uri and post_logout_redirect_uri.startswith(f"{WEB_ORIGIN}/")
    return RedirectResponse(post_logout_redirect_uri if allowed else f"{WEB_ORIGIN}/", 302)
