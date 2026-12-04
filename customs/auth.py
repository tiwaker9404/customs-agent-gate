"""Who is at the screen: Google sign-in, a signed session cookie, and roles per workspace.

A workspace with no members is open to anyone holding its id (the sandboxes judges open). Once someone signs in
and claims it, only its members get in: viewers can read, approvers can also run agents and rule on holds,
owners can also change the rules and the team. Agents keep using API keys. An approval made while signed in
records a verified identity, so two-person approval can't be met by typing two names.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from urllib.parse import urlencode

import httpx
from sqlalchemy import delete, select

from customs import db

COOKIE = "customs_session"
TTL_S = 7 * 24 * 3600
ROLES = ("viewer", "approver", "owner")
RANK = {r: i for i, r in enumerate(ROLES)}


def _secret() -> bytes:
    return ("session:" + (os.getenv("CUSTOMS_SESSION_SECRET") or os.getenv("CUSTOMS_SUBJECT_KEY") or "dev-only")).encode()


def _sign(payload: bytes) -> str:
    return base64.urlsafe_b64encode(hmac.new(_secret(), payload, hashlib.sha256).digest()).decode().rstrip("=")


def session_token(email: str, name: str | None = None) -> str:
    body = base64.urlsafe_b64encode(json.dumps({"e": email.lower(), "n": name, "x": int(time.time()) + TTL_S}).encode()).decode()
    return f"{body}.{_sign(body.encode())}"


def read_session(token: str | None) -> dict | None:
    if not token or "." not in token:
        return None
    body, sig = token.rsplit(".", 1)
    if not hmac.compare_digest(sig, _sign(body.encode())):
        return None
    try:
        d = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    except Exception:
        return None
    return d if d.get("x", 0) > time.time() else None


# --- members ---------------------------------------------------------------------------------------------------
def members(engine, tenant: str) -> dict[str, str]:
    """Who is on the workspace's team, read fresh each time: a removal or role change applies at once, on every
    instance (one small indexed read; there is no cache to go stale)."""
    m = db.members
    with engine.connect() as c:
        return dict(c.execute(select(m.c.email, m.c.role).where(m.c.tenant == tenant)).all())


def set_member(engine, tenant: str, email: str, role: str, by: str) -> str | None:
    """Add someone or change their role. Returns the role they had before (None if they're new)."""
    if role not in ROLES:
        raise ValueError(f"role must be one of {', '.join(ROLES)}")
    m = db.members
    with engine.begin() as c:
        before = c.execute(select(m.c.role).where(m.c.tenant == tenant, m.c.email == email.lower())).scalar()
        c.execute(delete(m).where(m.c.tenant == tenant, m.c.email == email.lower()))
        c.execute(m.insert().values(tenant=tenant, email=email.lower(), role=role, added_by=by.lower()))
    return before


def remove_member(engine, tenant: str, email: str) -> str | None:
    """Take someone off the team. Returns the role they had (None if they weren't on it)."""
    m = db.members
    with engine.begin() as c:
        before = c.execute(select(m.c.role).where(m.c.tenant == tenant, m.c.email == email.lower())).scalar()
        c.execute(delete(m).where(m.c.tenant == tenant, m.c.email == email.lower()))
    return before


# What a data subject or a webhook calls from outside: open even on a team workspace (each checks its own proof:
# a signed Slack request, a code sent to the person's address)
PUBLIC = ("/v1/privacy/requests", "/v1/slack/", "/v1/inbound")


def needed_role(method: str, path: str) -> str | None:
    # Open for a person's own submissions only. Reading the list of requests (people's addresses) needs a member.
    if path.startswith(PUBLIC) and method not in ("GET", "HEAD") and not path.endswith("/fulfil"):
        return None
    if method in ("GET", "HEAD", "OPTIONS") or path == "/v1/policy/preview":
        return "viewer"
    if path.startswith(("/v1/policy", "/v1/members", "/v1/keys", "/v1/shadow", "/v1/audit/export")) or path.endswith("/erase"):
        return "owner"
    return "approver"


# --- Google ------------------------------------------------------------------------------------------------------
def google_configured() -> bool:
    return bool(os.getenv("GOOGLE_CLIENT_ID") and os.getenv("GOOGLE_CLIENT_SECRET"))


def google_start(base_url: str, then: str) -> tuple[str, str]:
    state = secrets.token_urlsafe(16) + "." + base64.urlsafe_b64encode(then.encode()).decode()
    q = urlencode({"client_id": os.environ["GOOGLE_CLIENT_ID"], "redirect_uri": f"{base_url}/auth/google/callback",
                   "response_type": "code", "scope": "openid email profile", "state": state, "prompt": "select_account"})
    return f"https://accounts.google.com/o/oauth2/v2/auth?{q}", state


def google_finish(base_url: str, code: str, http: httpx.Client | None = None) -> dict:
    """Trade the code for an ID token and read the verified email from it (Google's tokeninfo checks it)."""
    from customs.http import using
    with using(http, timeout=10) as h:
        return _google_finish(h, base_url, code)


def _google_finish(h: httpx.Client, base_url: str, code: str) -> dict:
    tok = h.post("https://oauth2.googleapis.com/token", data={
        "code": code, "client_id": os.environ["GOOGLE_CLIENT_ID"], "client_secret": os.environ["GOOGLE_CLIENT_SECRET"],
        "redirect_uri": f"{base_url}/auth/google/callback", "grant_type": "authorization_code"}).json()
    info = h.get("https://oauth2.googleapis.com/tokeninfo", params={"id_token": tok.get("id_token", "")}).json()
    if info.get("aud") != os.environ["GOOGLE_CLIENT_ID"] or info.get("email_verified") not in (True, "true"):
        raise ValueError("Google didn't confirm this email")
    return {"email": info["email"].lower(), "name": info.get("name")}
