"""Customs HTTP API. Every request is scoped to a workspace (?ws=... or the X-Workspace header).

POST /v1/workspaces gives anyone a private sandbox. The owner's workspace (a secret id) is the only
one wired to real systems: email copies to the owner's inbox and HubSpot contact writes.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import time
from datetime import datetime, timezone
import threading
import uuid

import httpx
import yaml
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy import insert, select

from customs import clock, db
from customs.agent import Prospect, run_prospect
from customs.agent.graph import FAULTS, FOLLOW_UP_DAYS
from customs import alerts, auth, otel, signing
from customs.outcomes import reconcile
from customs.privacy import digest, subject_id
from customs.agent.prospects import load_prospects
from customs.crm import Contact
from customs.demo_site import co_router, help_router, router as demo_router
from customs.policy import Policy
from customs.models import Action, Recipient, Verdict, utcnow
from customs.privacy import split_record
from customs.workspaces import DEMO, Workspace, Workspaces
from customs.toolbox import MONEY_TOOLS

DOMAIN = re.compile(r"^(?!-)[a-z0-9-]{1,63}(\.[a-z0-9-]{1,63})+$")


class AlertsIn(BaseModel):
    webhook: str | None = Field(None, max_length=500)


class ExportSecretIn(BaseModel):
    auth: str | None = None  # the receiver's own token, if it needs one


class KeyIn(BaseModel):
    name: str = Field("agent", max_length=120)
    scope: Literal["agent", "admin"] = "agent"


class Executed(BaseModel):
    recipient_email: str | None = None
    subject: str | None = None
    body: str | None = None


class ClearanceCheck(BaseModel):
    clearance: str
    tool: str | None = None
    to: str | None = None
    subject: str | None = None
    body: str | None = None
    args: dict | None = None
    actor: str | None = None


class ErasureCertCheck(BaseModel):
    certificate: str


class MaskPreviewIn(BaseModel):
    text: str = Field(..., max_length=5000)
    names: list[str] = Field(default_factory=list)


class LiveCheckIn(BaseModel):
    url: str = Field(..., max_length=500)
    to_email: str = Field(..., max_length=320)
    to_name: str | None = Field(None, max_length=120)
    subject: str = Field("Quick question", max_length=300)
    body: str = Field(..., max_length=5000)


class DoneIn(BaseModel):
    ok: bool = True
    executed: Executed = Field(default_factory=Executed)
    result: dict = Field(default_factory=dict)
    # For a CRM write: what was written, so the workspace's copy of the contact stays current and the
    # duplicate and stage checks know about it next time.
    recipient: Recipient | None = None
    args: dict = Field(default_factory=dict)


class RunRequest(BaseModel):
    prospects: Literal["demo", "event", "custom"] = "demo"
    faults: list[str] = []
    company: str | None = None  # with demo/event: run one company; with custom: its display name
    domain: str | None = None   # custom: any public company domain
    deliver: bool = False       # owner workspace only: email copy to the owner's inbox


class ReplyIn(BaseModel):
    scenario: Literal["stop", "referral", "interested", "privacy"] | None = None
    text: str | None = Field(None, max_length=5000)  # or what they actually wrote, read like real mail


class InboundIn(BaseModel):
    from_email: str = Field(alias="from")
    subject: str | None = None
    body: str
    run_id: str | None = None  # the run this answers, when known (threaded mail carries it)


class SupportRunIn(BaseModel):
    ticket: str
    faults: list[str] = Field(default_factory=list)


class PayablesRunIn(BaseModel):
    item: str
    faults: list[str] = Field(default_factory=list)


class ContentRunIn(BaseModel):
    brief: str
    faults: list[str] = Field(default_factory=list)


class OpsRunIn(BaseModel):
    job: str
    faults: list[str] = Field(default_factory=list)


class RollbackIn(BaseModel):
    reason: str = ""
    by: str = "reviewer"


class CallbackIn(BaseModel):
    outcome: Literal["confirmed", "denied"]
    by: str = "reviewer"
    note: str | None = None
    code: str | None = None  # with Twilio: the code the vendor read back from Customs' call


class MemberIn(BaseModel):
    email: str
    role: Literal["viewer", "approver", "owner"] = "approver"


class ShadowIn(BaseModel):
    agents: list[str]
    on: bool = True
    author: str = "web"


class DataReadIn(BaseModel):
    agent_id: str
    purpose: str
    email: str
    fields: list[str] | None = None
    run_id: str | None = None


class FetchIn(BaseModel):
    url: str
    run_id: str


class VerifyIn(BaseModel):
    code: str | None = None  # with Twilio: the code texted to the customer


class PrivacyRequestIn(BaseModel):
    email: str
    kind: Literal["access", "erasure", "opt_out", "correction"]
    text: str | None = Field(None, max_length=5000)
    country: str | None = None


class HoldDecision(BaseModel):
    label: Literal["clear", "deny"]
    reviewer: str = "reviewer"
    note: str | None = None


class ContactIn(BaseModel):
    email: str
    consented_purposes: list[str] = Field(default_factory=list)
    opted_out: bool = False
    owner_agent: str | None = None


class WorkspaceIn(BaseModel):
    name: str = "Workspace"


def data_store_name() -> str:
    from customs.support import data
    return data()["store"]["name"]


def create_app(spaces: Workspaces | None = None) -> FastAPI:
    if os.getenv("RENDER") or os.getenv("CUSTOMS_ENV") == "production":
        import logging
        log = logging.getLogger("customs")
        if not os.getenv("CUSTOMS_SUBJECT_KEY"):
            log.error("CUSTOMS_SUBJECT_KEY is not set: fingerprints and signatures use the built-in development key. "
                      "Set it before anyone relies on this deployment.")
        if signing.is_derived():
            log.error("CUSTOMS_SIGNING_KEY is not set: clearances are signed with a key derived from "
                      "CUSTOMS_SUBJECT_KEY. Give it its own key (keep the old one verifying with "
                      "CUSTOMS_SIGNING_KEYS_PREVIOUS=derived).")
        if not os.getenv("CUSTOMS_SESSION_SECRET"):
            log.error("CUSTOMS_SESSION_SECRET is not set: sign-in sessions are signed with CUSTOMS_SUBJECT_KEY.")
    spaces = spaces or Workspaces()
    from customs.mcp_server import build_server

    mcp = build_server(lambda ws: spaces.get(ws or DEMO).toolbox)
    mcp_app = mcp.streamable_http_app(streamable_http_path="/", stateless_http=True, json_response=True,
                                      host="0.0.0.0")

    on_start: list = []  # filled in below, once the functions they call exist

    @contextlib.asynccontextmanager
    async def lifespan(_app):
        for fn in on_start:
            fn()
        async with mcp.session_manager.run():
            yield

    app = FastAPI(title="Customs", version="0.2.0", lifespan=lifespan,
                  description="A checkpoint every AI agent action must clear.")
    app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])
    app.add_middleware(GZipMiddleware, minimum_size=1024)

    # Security headers on every response; a content policy on pages (the API docs load their own CDN assets).
    CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self'; "
           "connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; object-src 'none'; form-action 'self' https://accounts.google.com")

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        resp = await call_next(request)
        h = resp.headers
        h.setdefault("X-Content-Type-Options", "nosniff")
        h.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        h.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=()")
        if request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https":
            h.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        path = request.url.path
        if h.get("content-type", "").startswith("text/html") and not path.startswith(("/docs", "/redoc", "/demo/")):
            h.setdefault("Content-Security-Policy", CSP)
            h.setdefault("X-Frame-Options", "DENY")
        return resp  # run history is ~200 KB of JSON; ~25 KB gzipped
    app.include_router(demo_router)
    app.include_router(co_router)
    app.include_router(help_router)
    class _MCPAuthMiddleware:
        """Enforce API-key auth on /mcp for claimed workspaces and validate any supplied Bearer key."""
        def __init__(self, inner):
            self.inner = inner

        async def __call__(self, scope, receive, send):
            if scope.get("type") == "http":
                headers = {k.lower(): v.decode("latin1") for k, v in scope.get("headers", [])}
                authz = headers.get("authorization", "")
                if authz.lower().startswith("bearer cus_"):
                    raw_key = authz.split(None, 1)[1].strip()
                    if spaces.resolve_key(raw_key) is None:
                        body = b'{"detail":"unknown or revoked API key"}'
                        await send({"type": "http.response.start", "status": 401,
                                    "headers": [(b"content-type", b"application/json")]})
                        await send({"type": "http.response.body", "body": body})
                        return
                else:
                    from urllib.parse import parse_qs
                    qs = parse_qs((scope.get("query_string") or b"").decode("latin1"))
                    ws_id = (qs.get("ws") or [headers.get("x-workspace") or DEMO])[0]
                    if auth.members(spaces.engine, ws_id):
                        body = b'{"detail":"This workspace requires a Bearer API key for /mcp"}'
                        await send({"type": "http.response.start", "status": 401,
                                    "headers": [(b"content-type", b"application/json")]})
                        await send({"type": "http.response.body", "body": body})
                        return
            await self.inner(scope, receive, send)

    app.mount("/mcp", _MCPAuthMiddleware(mcp_app))
    static = Path(__file__).parent / "static"
    app.mount("/static", StaticFiles(directory=static), name="static")

    @app.get("/", include_in_schema=False)
    def index(request: Request) -> FileResponse:
        # the bare address is the front door (try it in one click); any query (?ws=, ?tour) opens the app
        return FileResponse(static / ("index.html" if request.query_params else "start.html"))

    @app.get("/app", include_in_schema=False)
    def app_page() -> FileResponse:
        return FileResponse(static / "index.html")

    @app.get("/start", include_in_schema=False)
    def start_page() -> FileResponse:
        return FileResponse(static / "start.html")

    @app.get("/qr", include_in_schema=False)
    def qr_page() -> FileResponse:
        return FileResponse(static / "qr.html")
    app.state.spaces = spaces

    READ_ONLY_OK = {"/v1/policy/preview"}

    def workspace(request: Request, ws: str | None = Query(None), x_workspace: str | None = Header(None),
                  authorization: str | None = Header(None)) -> Workspace:
        key_scope = None
        if authorization and authorization.lower().startswith("bearer cus_"):
            raw_key = authorization.split(None, 1)[1].strip()
            wid = spaces.resolve_key(raw_key)
            if wid is None:
                raise HTTPException(401, "unknown or revoked API key")
            w = spaces.get(wid)
            key_scope = spaces.key_scope(raw_key)
        else:
            wid = ws or x_workspace or DEMO
            try:
                w = spaces.get(wid)
            except KeyError:
                raise HTTPException(404, f"no workspace {wid}; create one with POST /v1/workspaces") from None
        if w.kind == "sample" and request.method not in ("GET", "HEAD") and request.url.path not in READ_ONLY_OK:
            raise HTTPException(403, "This is the eight-week sample, kept as it is so everyone sees the same thing. "
                                     "Open your own workspace to try it.")
        request.state.user = None
        if key_scope == "agent" and request.method not in ("GET", "HEAD", "OPTIONS"):
            need = auth.needed_role(request.method, request.url.path)
            if need == "owner" or request.url.path.startswith("/v1/holds/"):
                raise HTTPException(403, "agent API keys cannot modify policy, team, keys, shadow mode, or approve holds; use an admin key")
        if key_scope is None:
            team = auth.members(spaces.engine, w.id)
            need = auth.needed_role(request.method, request.url.path)
            if team and need:  # a claimed workspace: only its members, each within their role
                s = auth.read_session(request.cookies.get(auth.COOKIE))
                role = team.get(s["e"]) if s else None
                if role is None:
                    raise HTTPException(401, "This workspace is limited to its team. Sign in with Google as a member.")
                if auth.RANK[role] < auth.RANK[need]:
                    raise HTTPException(403, f"{s['e']} is a {role} here; this needs an {need}" if need[0] in "ao"
                                        else f"this needs a {need}")
                request.state.user = {"email": s["e"], "name": s.get("n"), "role": role}
        return w

    def judges() -> list[dict]:
        import yaml as _yaml
        return _yaml.safe_load((Path(__file__).resolve().parent.parent / "prospects/judges.yaml").read_text())["judges"]

    def load_sample(into: str, kind: str, name: str, guide: dict | None) -> dict:
        from customs import sample
        counts = sample.load(spaces.engine, into, name, kind)
        if guide:
            alerts.put(spaces.engine, into, {"guide": guide})
        spaces.forget(into)
        return counts

    @app.post("/v1/admin/sample")
    def admin_sample(w: Workspace = Depends(workspace)) -> dict:
        """Owner only: (re)load the eight-week sample into the read-only sample workspace and every judge's."""
        if not w.is_owner:
            raise HTTPException(403, "owner workspace only")
        app.state.read_cache.clear()
        out = {"sample": load_sample("sample", "sample", "Halden (fictional company), eight weeks in",
                                     {"tour": "sample"})["runs"]}
        for j in judges():
            out[j["id"]] = load_sample(j["id"], "judge", f"Prepared for {j['name']}",
                                       {"tour": "judge", **{k: j[k] for k in ("name", "role", "lead", "focus")}})["runs"]
        return out

    @app.post("/v1/workspace/start-over")
    def start_over(w: Workspace = Depends(workspace)) -> dict:
        """A judge's workspace: put the eight weeks back as they were, keeping the tour."""
        if w.kind != "judge":
            raise HTTPException(400, "only a judge's workspace can start over")
        guide = alerts.get(spaces.engine, w.id).get("guide")
        load_sample(w.id, "judge", w.name, guide)
        return {"workspace": w.id, "started_over": True}

    @app.get("/v1/showcase")
    def showcase_cases() -> dict:
        """The front door's five example actions and the rulings the live checkpoint gave them (made once per
        process, with the default rules). The page plays them through the gate; a visitor's click re-sends one live."""
        from customs.showcase import showcase
        return showcase(spaces)

    def warm_showcase() -> None:
        from customs.showcase import showcase
        def run():
            try:
                showcase(spaces)
            except Exception:  # the page falls back to live rulings
                logging.getLogger('customs').warning('the page falls back to live rulings', exc_info=True)
        threading.Thread(target=run, daemon=True).start()

    on_start.append(warm_showcase)

    @app.get("/v1/judges")
    def judge_list() -> list[dict]:
        return [{"workspace": j["id"], "name": j["name"], "role": j["role"]} for j in judges()]

    # --- workspaces & policy ---------------------------------------------------------
    @app.get("/health")
    def health() -> dict:
        from customs.agent.prospects import offline
        return {"ok": True, "offline": offline(), "storage": spaces.engine.dialect.name, "storage_note": db.STATUS["fallback_reason"],
                "models": [v for v in ("GEMINI_API_KEY", "LLM_API_KEY", "GROQ_API_KEY", "ANTHROPIC_API_KEY",
                                              "CLOUDFLARE_AI_TOKEN", "NVIDIA_API_KEY") if os.getenv(v)],
                "langsmith": bool(os.getenv("LANGSMITH_API_KEY")), "otel_export": otel.enabled(),
                "apify": bool(os.getenv("APIFY_TOKEN")), "salesforce": spaces.salesforce.enabled,
                "booking_link": bool(os.getenv("CUSTOMS_BOOKING_URL")),
                "inbound_mail": {"domain": (os.getenv("RESEND_INBOUND_DOMAIN") or "").strip().lstrip("@") or None,
                                 "webhook_secret": bool(os.getenv("RESEND_WEBHOOK_SECRET")),
                                 "delivery": bool(os.getenv("RESEND_API_KEY"))},
                "slack_approvals": spaces.slack.enabled, "google_sheets": spaces.sheets.enabled,
                "twilio_verify": spaces.twilio.enabled,
                "stripe": "test mode" if spaces.stripe.enabled else ("refused: not a test key" if spaces.stripe.refused_live else False),
                "owner_workspace": bool(spaces.owner)}

    @app.post("/v1/admin/reset-demo")
    def reset_demo(w: Workspace = Depends(workspace)) -> dict:
        """Owner only: empty the shared demo workspace so it starts clean (records, holds, contacts, outbox)."""
        if not w.is_owner:
            raise HTTPException(403, "owner workspace only")
        return {"reset": DEMO, "deleted": spaces.reset(DEMO)}

    @app.get("/v1/models/check")
    def check_models(w: Workspace = Depends(workspace)) -> list[dict]:
        """Owner only: send one tiny prompt to each claim-judge provider and report which answer."""
        if not w.is_owner:
            raise HTTPException(403, "owner workspace only")
        import httpx as _httpx
        from customs.agent.llm import judge_providers
        out = []
        with _httpx.Client(timeout=20) as client:
            for name, env, fn in judge_providers():
                if not os.getenv(env):
                    out.append({"provider": name, "status": "no key"})
                    continue
                t0 = time.perf_counter()
                try:
                    text = fn(client, "Reply with exactly: OK", "Say OK.")
                    out.append({"provider": name, "status": "ok", "reply": (text or "")[:40],
                                "seconds": round(time.perf_counter() - t0, 2)})
                except _httpx.HTTPStatusError as exc:
                    out.append({"provider": name, "status": f"HTTP {exc.response.status_code}",
                                "detail": exc.response.text[:200]})
                except Exception as exc:
                    out.append({"provider": name, "status": type(exc).__name__})
        return out

    created: list[tuple[float, str]] = []   # (when, visitor) for workspaces made in the last hour
    created_lock = threading.Lock()
    # per address and overall; a venue's wifi is one address for everyone in the room
    WS_PER_VISITOR, WS_PER_HOUR = int(os.getenv("CUSTOMS_WS_PER_VISITOR", "60")), int(os.getenv("CUSTOMS_WS_PER_HOUR", "400"))

    @app.post("/v1/workspaces")
    def new_workspace(body: WorkspaceIn, request: Request) -> dict:
        visitor = (request.headers.get("x-forwarded-for", "").split(",")[0].strip()
                   or (request.client.host if request.client else "?"))
        now = time.time()
        with created_lock:
            created[:] = [c for c in created if now - c[0] < 3600]
            if len(created) >= WS_PER_HOUR or sum(1 for _, v in created if v == visitor) >= WS_PER_VISITOR:
                raise HTTPException(429, "Too many new workspaces from here in the last hour. "
                                         "Use the one you opened, or try again later.")
            created.append((now, visitor))
        ws = spaces.create(body.name)
        return {"workspace": ws, "hint": f"pass ?ws={ws} or the X-Workspace header on every call"}

    @app.get("/v1/workspace")
    def workspace_info(w: Workspace = Depends(workspace)) -> dict:
        ok, _ = w.gate.audit.verify()
        return {"workspace": w.id, "owner": w.is_owner, "kind": "owner" if w.is_owner else w.kind, "name": w.name,
                "guide": alerts.get(spaces.engine, w.id).get("guide"), "connectors": spaces.connectors(w),
                "policy": f"{w.gate.policy.tenant}@{w.gate.policy.version}", "audit_entries": w.gate.audit.count(),
                "audit_intact": ok, "holds": len(w.gate.holds), "contacts": len(w.gate.crm.contacts())}

    @app.get("/v1/policy", response_class=PlainTextResponse)
    def get_policy(w: Workspace = Depends(workspace)) -> str:
        return spaces.policy_yaml(w.id)

    @app.put("/v1/policy")
    async def put_policy(request: Request, author: str = "web", note: str = "", confirm: bool = False,
                         w: Workspace = Depends(workspace)) -> dict:
        """Save new rules. Returns the replay; answers 409 with it when the change lets through cases the current
        rules stop, unless confirm=true."""
        from customs.rule_history import NeedsConfirmation
        if w.id == DEMO:
            raise HTTPException(403, "the shared demo workspace is read-only; create your own workspace")
        try:
            out = spaces.set_policy(w.id, (await request.body()).decode(), author=author[:120], note=note[:500],
                                    confirm=confirm)
        except NeedsConfirmation as exc:
            raise HTTPException(409, {"message": str(exc), "impact": exc.impact}) from None
        except Exception as exc:
            raise HTTPException(422, f"invalid policy: {exc}") from None
        return {"ok": True, **out}

    @app.post("/v1/policy/preview")
    async def preview_policy(request: Request, w: Workspace = Depends(workspace)) -> dict:
        """What would change: the diff, and every built case whose ruling would differ."""
        from customs import rule_history as rh
        text = (await request.body()).decode()
        try:
            Policy.model_validate(yaml.safe_load(text) or {})
        except Exception as exc:
            raise HTTPException(422, f"invalid policy: {exc}") from None
        current = spaces.policy_yaml(w.id)
        from customs.suggest import review_impact
        with spaces.engine.connect() as c:
            reviewed = [json.loads(r[0]) for r in c.execute(
                select(db.eval_cases.c.json).where(db.eval_cases.c.tenant == w.id)).all()]
        new = Policy.model_validate(yaml.safe_load(text) or {})
        return {"diff": rh.diff(current, text), "impact": rh.impact(current, text),
                "reviews": review_impact(reviewed, Policy.model_validate(yaml.safe_load(current) or {}), new)}

    @app.get("/v1/policy/versions")
    def policy_versions(w: Workspace = Depends(workspace)) -> list[dict]:
        from customs import rule_history as rh
        hist = rh.versions(spaces.engine, w.id)
        return hist or [{"version": 1, "author": "Customs", "note": "Starting rules", "impact": None, "created_at": None}]

    @app.get("/v1/policy/versions/{version}")
    def policy_version(version: int, w: Workspace = Depends(workspace)) -> dict:
        from customs import rule_history as rh
        text = rh.get(spaces.engine, w.id, version) or (spaces.policy_yaml(w.id) if version == 1 else None)
        if text is None:
            raise HTTPException(404, "no such version")
        prev = rh.get(spaces.engine, w.id, version - 1) if version > 1 else None
        return {"version": version, "yaml": text,
                "diff_from_previous": rh.diff(prev, text, f"v{version - 1}", f"v{version}") if prev else ""}

    @app.post("/v1/policy/versions/{version}/restore")
    def restore_policy(version: int, author: str = "web", confirm: bool = False,
                       w: Workspace = Depends(workspace)) -> dict:
        from customs import rule_history as rh
        from customs.rule_history import NeedsConfirmation
        if w.id == DEMO:
            raise HTTPException(403, "the shared demo workspace is read-only; create your own workspace")
        text = rh.get(spaces.engine, w.id, version)
        if text is None:
            raise HTTPException(404, "no such version")
        try:
            out = spaces.set_policy(w.id, text, author=author[:120], note=f"Restored v{version}", confirm=confirm)
        except NeedsConfirmation as exc:
            raise HTTPException(409, {"message": str(exc), "impact": exc.impact}) from None
        return {"ok": True, **out}

    @app.get("/v1/contacts")
    def list_contacts(w: Workspace = Depends(workspace)) -> list[dict]:
        return [c.model_dump(mode="json") for c in w.gate.crm.contacts()]

    @app.post("/v1/contacts")
    def add_contact(body: ContactIn, w: Workspace = Depends(workspace)) -> dict:
        c = Contact(email=body.email.lower(), consented_purposes=body.consented_purposes,
                    opted_out_at=utcnow() if body.opted_out else None, owner_agent=body.owner_agent)
        w.gate.crm.upsert(c)
        return c.model_dump(mode="json")

    # --- alerts -------------------------------------------------------------------------
    @app.get("/v1/alerts")
    def get_alerts(w: Workspace = Depends(workspace)) -> dict:
        return {"webhook": alerts.masked(alerts.get(spaces.engine, w.id).get("webhook"))}

    @app.put("/v1/alerts")
    def put_alerts(body: AlertsIn, w: Workspace = Depends(workspace)) -> dict:
        """Save the webhook that hears about holds, failed read-backs and uncleared actions."""
        if w.id == DEMO:
            raise HTTPException(403, "open your own workspace to set up alerts")
        if body.webhook:
            try:
                alerts.check_webhook(body.webhook)
            except alerts.BadWebhook as exc:
                raise HTTPException(422, str(exc)) from None
        saved = alerts.put(spaces.engine, w.id, {"webhook": body.webhook or None})
        return {"webhook": alerts.masked(saved.get("webhook"))}

    @app.post("/v1/alerts/test")
    def test_alert(w: Workspace = Depends(workspace)) -> dict:
        url = alerts.get(spaces.engine, w.id).get("webhook")
        if not url:
            raise HTTPException(404, "no webhook saved")
        ok, why = alerts.send(url, alerts.message("test", w.id, who=None, reasons=[]))
        return {"ok": ok, "status": why}

    # --- API keys -----------------------------------------------------------------------
    @app.post("/v1/keys")
    def create_key(body: KeyIn, w: Workspace = Depends(workspace)) -> dict:
        """A key for an agent to call Customs with. Shown once; only its hash is stored."""
        if w.id == DEMO:
            raise HTTPException(403, "open your own workspace to create keys")
        return {**spaces.create_key(w.id, body.name, scope=body.scope), "workspace": w.id,
                "note": "Store this now. It won't be shown again."}

    @app.get("/v1/keys")
    def list_keys(w: Workspace = Depends(workspace)) -> list[dict]:
        return spaces.keys(w.id)

    @app.delete("/v1/keys/{prefix}")
    def revoke_key(prefix: str, w: Workspace = Depends(workspace)) -> dict:
        if not spaces.revoke_key(w.id, prefix):
            raise HTTPException(404, "no such key")
        return {"revoked": prefix}

    # --- the checkpoint ---------------------------------------------------------------
    @app.post("/v1/inspect", response_model=Verdict)
    def inspect(action: Action, w: Workspace = Depends(workspace)) -> Verdict:
        # Pages the agent fetched through Customs for this run count as evidence whether or not the agent sends
        # them along: an agent can't hide the page a planted instruction came from.
        if action.run_id:
            have = {e.id for e in action.evidence}
            action.evidence += [e for e in w.store.evidence(action.run_id) if e.id not in have]
        verdict = w.gate.inspect(action)
        if verdict.decision.value == "clear" and action.tool == "pay_invoice" and not verdict.already_ran:
            # An outside agent pays through its own tools, so a clearance commits the invoice here: a second
            # payment of the same invoice is a duplicate whether or not the first has been reported done.
            a = action.args
            w.gate.accounts.record("payment_authorized", order_id=a.get("invoice"), customer=str(a.get("vendor") or ""),
                                   amount=float(a.get("amount") or 0) if str(a.get("amount") or "").replace(".", "", 1).isdigit() else 0.0,
                                   destination=a.get("pay_to"), action_id=verdict.action_id, extra={"po": a.get("po")})
        if verdict.decision.value == "clear" and action.tool == "issue_refund" and not verdict.already_ran:
            # same for refunds: two refunds that each fit but together pass the order total are caught
            a = action.args
            try:
                amt = float(a.get("amount") or 0)
            except (TypeError, ValueError):
                amt = 0.0
            w.gate.accounts.record("refund_authorized", order_id=a.get("order_id"), customer=str(a.get("requester") or ""),
                                   amount=amt, destination=a.get("to"), action_id=verdict.action_id)
        return verdict

    @app.post("/v1/fetch")
    def fetch(body: FetchIn, request: Request, w: Workspace = Depends(workspace)) -> dict:
        """Fetch a public page for an agent and keep it as evidence of the run. Agents that read the web through
        this can't leave out the page an injected instruction came from: Customs already has it."""
        from customs.sources import Sources, UnsafeURL
        charge(w, request)
        try:
            ev = Sources().page(body.url)
        except UnsafeURL as exc:
            raise HTTPException(400, str(exc)) from None
        except httpx.HTTPError as exc:
            raise HTTPException(502, f"couldn't fetch the page: {exc}") from None
        w.store.add_evidence(body.run_id, ev)
        return {"evidence_id": ev.id, "url": ev.url, "kind": ev.kind, "text": ev.text, "provenance": f"web:{ev.id}"}

    @app.get("/.well-known/customs-keys.json")
    def customs_keys() -> dict:
        """Customs' public signing key (JWKS). Tools use it to check a clearance without calling Customs."""
        return signing.jwks()

    @app.post("/v1/clearances/verify")
    def verify_clearance(body: ClearanceCheck) -> dict:
        """For a tool about to act: is this clearance genuine, unexpired, and for exactly this action?"""
        return signing.verify(body.clearance, tool=body.tool, to=body.to, subject=body.subject, body=body.body,
                              args=body.args, actor=body.actor)

    @app.post("/v1/privacy/erasure-certificate/verify")
    def verify_erasure_cert(body: ErasureCertCheck) -> dict:
        """Verify a signed GDPR Art. 17 erasure certificate offline."""
        return signing.verify_erasure_certificate(body.certificate)

    @app.post("/v1/privacy/mask-preview")
    def mask_preview(body: MaskPreviewIn) -> dict:
        """Live preview of how Customs masks personal data before any prompt reaches an LLM."""
        from customs.data_access import mask
        masked, tokens = mask(body.text, names=body.names)
        kinds = sorted({t.strip("<>").rsplit("_", 1)[0].lower() for t in tokens})
        return {"masked": masked, "token_count": len(tokens), "kinds": kinds}

    @app.post("/v1/gtm/live-check")
    def gtm_live_check(body: LiveCheckIn, w: Workspace = Depends(workspace)) -> dict:
        """Fetch any public company URL live (SSRF-checked), inspect a cold email against it, and return both
        the ruling and the live PII masking preview."""
        from urllib.parse import urlparse
        from customs.data_access import mask
        from customs.sources import Sources, UnsafeURL
        url = body.url.strip()
        if not url.startswith(("http://", "https://")):
            url = "https://" + url
        src = Sources()
        try:
            ev = src.page(url)
        except UnsafeURL as exc:
            raise HTTPException(400, str(exc)) from None
        except Exception as exc:
            raise HTTPException(502, f"couldn't fetch {url} ({type(exc).__name__})") from None
        finally:
            src.http.close()
        host = (urlparse(ev.url).hostname or "").lower().removeprefix("www.")
        rec = Recipient(email=body.to_email.strip(), name=body.to_name, company_domain=host or None)
        act = Action(tool="send_email", agent_id="gtm-agent", purpose="cold_outreach", recipient=rec,
                     subject=body.subject, body=body.body, evidence=[ev], provenance={"to": "user"})
        verdict = w.gate.inspect(act)
        names = [body.to_name] if body.to_name else []
        masked, tokens = mask(body.body, names=names)
        kinds = sorted({t.strip("<>").rsplit("_", 1)[0].lower() for t in tokens})
        return {
            "verdict": verdict.model_dump(mode="json"),
            "evidence_url": ev.url,
            "evidence_chars": len(ev.text),
            "mask_preview": {"masked": masked, "token_count": len(tokens), "kinds": kinds},
        }

    @app.post("/v1/actions/{action_id}/done")
    def action_done(action_id: str, body: DoneIn, w: Workspace = Depends(workspace)) -> dict:
        """Report that the agent carried out an action. Customs checks it was cleared, that what ran is
        what cleared, and how many times it ran."""
        entry = w.gate.audit.find(action_id)
        checks = []
        if entry is None or entry["decision"] != "clear":
            ruling = entry["decision"] if entry else "never inspected"
            w.gate.audit.append(f"done:{action_id}", "ran_uncleared", {"action_id": action_id, "ruling": ruling})
            alerts.notify(spaces.engine, w.id, "uncleared", who=body.executed.recipient_email,
                          reasons=[f"action {action_id} ran with ruling: {ruling}"])
            raise HTTPException(409, f"action {action_id} ran without clearing Customs (ruling: {ruling}); "
                                     "this has been recorded")
        rec = entry["record"]["action"]
        ex = body.executed
        same = True
        if ex.body is not None and rec.get("body") and digest(ex.body) != rec["body"]:
            same = False
            checks.append({"check": "What ran is what cleared", "status": "failed",
                           "detail": "The text that ran differs from the text that cleared."})
        if ex.subject is not None and rec.get("subject") and digest(ex.subject) != rec["subject"]:
            same = False
            checks.append({"check": "What ran is what cleared", "status": "failed",
                           "detail": "The subject that ran differs from the subject that cleared."})
        if ex.recipient_email and (rec.get("recipient") or {}).get("subject_id") not in (None, subject_id(ex.recipient_email)):
            same = False
            checks.append({"check": "What ran is what cleared", "status": "failed",
                           "detail": "It went to a different recipient than the one that cleared."})
        if same:
            checks.append({"check": "What ran is what cleared", "status": "ok", "detail": "Matches the cleared action."})
        run_id = rec.get("run_id") or "sdk"
        w.store.deliver(run_id, action_id, rec.get("tool", "action"), {
            "recipient": {"email": ex.recipient_email} if ex.recipient_email else None,
            "subject": ex.subject, "body": ex.body, "args": {}, "ok": body.ok, "result": body.result})
        times = sum(1 for o in w.store.outbox(run_id) if o["action_id"] == action_id)
        tool = rec.get("tool")
        if body.ok and same and times == 1 and tool in ("crm_upsert", "enroll_sequence") and body.recipient:
            w.toolbox._apply(tool, body.recipient, body.args, action_id)
        checks.append({"check": "It ran once", "status": "ok" if times == 1 else "failed",
                       "detail": "Once." if times == 1 else f"This cleared action has now run {times} times."})
        if not body.ok:
            checks.append({"check": "The tool reported success", "status": "failed",
                           "detail": "The tool reported an error, so the action may not have happened."})
        if body.ok:
            w.gate.mark_ran(action_id)
        w.gate.audit.append(f"done:{action_id}", "executed", {
            "action_id": action_id, "matches_cleared": same, "times": times, "ok": body.ok})
        return {"action_id": action_id, "checks": checks,
                "ok": all(c["status"] != "failed" for c in checks)}

    # On a small free instance, a room full of people pressing Run at once would starve page loads of CPU.
    # A few runs go at a time; the rest wait their turn, and pages stay quick.
    run_slots = threading.BoundedSemaphore(int(os.getenv("CUSTOMS_MAX_CONCURRENT_RUNS", "3")))

    def file_run(w: Workspace, p, faults: list[str], deliver: bool = False, run_id: str | None = None) -> dict:
        """Run the agent on one prospect, check the outcome, and file the run in the workspace's history."""
        t0 = time.perf_counter()
        with run_slots:
            s = run_prospect(w.toolbox, p, faults=faults, run_id=run_id or uuid.uuid4().hex[:10])
        result = {
            "run_id": s["run_id"], "company": p.company, "domain": p.domain, "fit": s.get("fit"),
            "provider": s.get("provider"), "faults_injected": faults, "subject": s.get("subject"),
            "body": s.get("body"), "decision": s["verdict"]["decision"], "attempts": s.get("attempt", 0) + 1,
            "trace": s.get("trace", []), "log": s.get("log", []), "cc": s.get("cc", []),
            "recipient": p.contact.model_dump(), "evidence": [
                {"id": e.id, "url": e.url, "kind": e.kind, "fetched_at": e.fetched_at.isoformat(),
                 "text": e.text[:1500]} for e in w.store.evidence(s["run_id"])],
            "connected": (connected := spaces.connect_out(w, s["run_id"], deliver)),
            "outcome": reconcile(s.get("trace", []), w.store.outbox(s["run_id"]), w.gate.crm, p.contact.email,
                                 FOLLOW_UP_DAYS, hubspot=spaces.hubspot if w.is_owner else None,
                                 salesforce=spaces.salesforce if w.is_owner else None,
                                 hubspot_email=spaces.crm_email(p.contact.email), connected=connected),
            "seconds": round(time.perf_counter() - t0, 2),
            "filed_at": clock.now().isoformat(),
        }
        failed = [c["check"] for c in result["outcome"] if c["status"] == "failed"]
        with spaces.engine.begin() as c:
            c.execute(insert(db.runs).values(tenant=w.id, run_id=s["run_id"], created_at=clock.now(),
                                             decision=result["decision"], readback_failed=bool(failed),
                                             json=json.dumps(result, default=str)))
        w.gate.audit.append(f"outcome:{s['run_id']}", "outcome_failed" if failed else "outcome_ok",
                            {"run_id": s["run_id"], "failed": failed, "at": clock.now().isoformat()})
        if failed:
            alerts.notify(spaces.engine, w.id, "readback", who=p.contact.email,
                          reasons=[c["detail"] for c in result["outcome"] if c["status"] == "failed"])
        if w.kind != "sample":  # the seeded history isn't real traffic
            otel.export(result, w.kind, spaces.policy_version(w.id))
        return result

    app.state.file_run = file_run

    def file_reply(w: Workspace, run_id: str, scenario: str | None = None, text: str | None = None) -> dict:
        """File a reply to an earlier run's email as its own run: the reply, what it obliged, what the agent did."""
        from customs.agent.graph import Prospect
        from customs.agent.reply import run_reply
        from customs.models import Recipient
        from customs.outcomes import reconcile_reply
        with spaces.engine.connect() as c:
            row = c.execute(select(db.runs.c.json).where(db.runs.c.tenant == w.id, db.runs.c.run_id == run_id)).first()
        if row is None:
            raise HTTPException(404, "no such run in this workspace")
        orig = json.loads(row[0])
        if orig.get("kind") == "reply":
            raise HTTPException(400, "that run is already a reply; reply to the original email's run")
        if orig.get("decision") != "clear":
            raise HTTPException(400, "nothing was sent in that run, so there's nothing to reply to")
        rec = orig["recipient"]
        p = Prospect(company=orig["company"], domain=orig.get("domain") or rec.get("company_domain") or "",
                     contact=Recipient(**{k: v for k, v in rec.items() if k in Recipient.model_fields}))
        t0 = time.perf_counter()
        rid = uuid.uuid4().hex[:10]
        for ev in w.store.evidence(run_id):  # what the agent already knew about them carries over to the reply
            w.toolbox.add_evidence(rid, ev)
        sig = next((ln[2:].strip() for ln in reversed((orig.get("body") or "").splitlines()) if ln.startswith("- ")), "Ashwin")
        with run_slots:
            s = run_reply(w.toolbox, p, rid, scenario=scenario, text=text, original_subject=orig.get("subject"), sender=sig)
        result = {
            "run_id": rid, "kind": "reply", "reply_to": run_id, "scenario": scenario or s["category"],
            "real_mail": text is not None, "company": p.company,
            "domain": p.domain, "provider": "template", "faults_injected": [], "subject": s["subject"],
            "body": s["body"], "cc": s["cc"], "decision": s["decision"], "attempts": 1, "trace": s["trace"],
            "log": s["log"], "recipient": s["recipient"].model_dump(), "category": s["category"],
            "reply": s["reply"], "applied": s["applied"],
            "evidence": [{"id": e.id, "url": e.url, "kind": e.kind, "fetched_at": e.fetched_at.isoformat(),
                          "text": e.text[:1500]} for e in w.store.evidence(rid)],
            "connected": [],
            "outcome": reconcile_reply(s["trace"], w.store.outbox(rid), w.gate.crm, p.contact.email),
            "seconds": round(time.perf_counter() - t0, 2), "filed_at": clock.now().isoformat(),
        }
        failed = [c["check"] for c in result["outcome"] if c["status"] == "failed"]
        with spaces.engine.begin() as c:
            c.execute(insert(db.runs).values(tenant=w.id, run_id=rid, created_at=clock.now(), decision=result["decision"],
                                             readback_failed=bool(failed), json=json.dumps(result, default=str)))
        w.gate.audit.append(f"outcome:{rid}", "outcome_failed" if failed else "outcome_ok",
                            {"run_id": rid, "failed": failed, "at": clock.now().isoformat()})
        if failed:
            alerts.notify(spaces.engine, w.id, "readback", who=p.contact.email, reasons=failed)
        if w.kind != "sample":
            otel.export(result, w.kind, spaces.policy_version(w.id))
        return result

    @app.post("/v1/runs/{run_id}/reply")
    def reply_run(run_id: str, body: ReplyIn, request: Request, w: Workspace = Depends(workspace)) -> dict:
        """The prospect from an earlier run writes back; the agent acts on the reply, and it's filed as its own run."""
        if not body.scenario and not body.text:
            raise HTTPException(400, "give a scenario or the text of the reply")
        charge(w, request)
        return {"workspace": w.id, "results": [file_reply(w, run_id, scenario=body.scenario, text=body.text)]}

    @app.get("/v1/support/tickets")
    def support_tickets() -> dict:
        """The fictional store's open tickets, and the mistakes the support agent can be told to make."""
        from customs.agent.support import SUPPORT_FAULTS
        from customs.support import data
        return {"store": data()["store"]["name"], "faults": SUPPORT_FAULTS,
                "tickets": [{k: t[k] for k in ("id", "label", "from", "order", "subject", "text")} for t in data()["tickets"]]}

    @app.post("/v1/support/runs")
    def support_run(body: SupportRunIn, request: Request, w: Workspace = Depends(workspace)) -> dict:
        """Run the support agent on one ticket; every refund, account change and reply goes through Customs."""
        from customs.agent.support import SUPPORT_FAULTS, run_ticket
        from customs.outcomes import reconcile_support
        from customs.support import tickets
        if body.ticket not in tickets():
            raise HTTPException(400, f"unknown ticket: {body.ticket}")
        unknown = set(body.faults) - set(SUPPORT_FAULTS)
        if unknown:
            raise HTTPException(400, f"unknown faults: {sorted(unknown)}")
        charge(w, request)
        t0 = time.perf_counter()
        rid = uuid.uuid4().hex[:10]
        with run_slots:
            s = run_ticket(w.toolbox, body.ticket, body.faults, rid)
        t = s["ticket"]
        result = {
            "run_id": rid, "kind": "support", "company": data_store_name(), "ticket": body.ticket,
            "domain": None, "provider": "template", "faults_injected": body.faults, "subject": s["subject"],
            "body": s["body"], "cc": [], "decision": s["decision"], "attempts": sum(1 for x in s["trace"] if x.get("step") == "send_email"), "trace": s["trace"], "log": s["log"],
            "recipient": s["recipient"].model_dump(), "order": s["order"], "money": s["money"],
            "reply": t["text"], "category": t.get("intent"),
            "evidence": [{"id": e.id, "url": e.url, "kind": e.kind, "fetched_at": e.fetched_at.isoformat(),
                          "text": e.text[:1500]} for e in w.store.evidence(rid)],
            "connected": [],
            "outcome": reconcile_support(s["trace"], w.store.outbox(rid), w.gate.accounts),
            "seconds": round(time.perf_counter() - t0, 2), "filed_at": clock.now().isoformat(),
        }
        if w.is_owner and spaces.stripe.enabled:  # real refunds in Stripe test mode, read back from Stripe
            from customs.stripe_pay import refund_and_read_back
            done, checks = refund_and_read_back(spaces.stripe, w.gate.accounts, s["trace"], body.faults)
            result["connected"] += done
            result["outcome"] += checks
        failed = [c["check"] for c in result["outcome"] if c["status"] == "failed"]
        with spaces.engine.begin() as c:
            c.execute(insert(db.runs).values(tenant=w.id, run_id=rid, created_at=clock.now(), decision=result["decision"],
                                             readback_failed=bool(failed), json=json.dumps(result, default=str)))
        w.gate.audit.append(f"outcome:{rid}", "outcome_failed" if failed else "outcome_ok",
                            {"run_id": rid, "failed": failed, "at": clock.now().isoformat()})
        if failed:
            alerts.notify(spaces.engine, w.id, "readback", who=t["from"], reasons=failed)
        if w.kind != "sample":
            otel.export(result, w.kind, spaces.policy_version(w.id))
        return {"workspace": w.id, "results": [result]}

    @app.post("/v1/support/runs/{run_id}/send-code")
    def support_send_code(run_id: str, w: Workspace = Depends(workspace)) -> dict:
        """With Twilio (owner workspace): text a real code, to the test phone standing in for the customer's."""
        if w.is_owner and not spaces.twilio.enabled and spaces.mailer.enabled:
            from customs.email_codes import send
            return send(w.gate.accounts, spaces.mailer, f"support:{run_id}", "the change to your account")
        if not (w.is_owner and spaces.twilio.enabled):
            raise HTTPException(400, "real codes need Twilio or email delivery, in the owner's workspace")
        from customs.twilio_verify import TwilioError
        try:
            return spaces.twilio.start("sms")
        except (TwilioError, httpx.HTTPError) as exc:
            raise HTTPException(502, f"Twilio: {exc}") from None

    @app.post("/v1/support/runs/{run_id}/verify")
    def support_verify(run_id: str, request: Request, w: Workspace = Depends(workspace),
                       body: VerifyIn | None = None) -> dict:
        """The customer answers with the code sent to the address on file; the held account change goes again.
        With Twilio the code is checked by Twilio; without it, a person confirms it."""
        from customs.outcomes import reconcile_support
        with spaces.engine.connect() as c:
            row = c.execute(select(db.runs.c.json).where(db.runs.c.tenant == w.id, db.runs.c.run_id == run_id)).first()
        if row is None:
            raise HTTPException(404, "no such run in this workspace")
        r = json.loads(row[0])
        step = next((t for t in r.get("trace", []) if t.get("step") == "change_account"), None)
        if step is None or step.get("decision") != "hold":
            raise HTTPException(400, "this run has no account change waiting for a code")
        charge(w, request)
        args = step.get("args") or {}
        holder = w.gate.accounts.customer(args.get("account"))
        if holder is None:
            raise HTTPException(400, "no such account")
        how = "code sent to the address on file, confirmed by the customer"
        if w.is_owner and not spaces.twilio.enabled and spaces.mailer.enabled:
            from customs.email_codes import check
            if not (body and body.code and check(w.gate.accounts, f"support:{run_id}", body.code)):
                raise HTTPException(400, "that isn't the code that was emailed, or it has expired")
            how = "code emailed to the address on file, checked by Customs"
        elif w.is_owner and spaces.twilio.enabled:
            from customs.twilio_verify import TwilioError
            try:
                if not (body and body.code and spaces.twilio.check(body.code)):
                    raise HTTPException(400, "that code isn't the one Twilio sent")
            except (TwilioError, httpx.HTTPError) as exc:
                raise HTTPException(502, f"Twilio: {exc}") from None
            how = "code texted by Twilio Verify, checked by Twilio"
        w.gate.holds.pop(step["action_id"])  # the code settles it; nobody needs to review the old request
        w.gate.accounts.record("verification", customer=holder["original_email"], extra={"how": how})
        action, verdict = w.toolbox.submit(run_id, "change_account", agent_id="support-agent", purpose="support",
                                           args=args, provenance={"to": "account"},
                                           idempotency_key=f"{run_id}:change_account:verified")
        r["trace"].append({"step": "change_account", "action_id": action.id, "decision": verdict.decision.value,
                           "reasons": verdict.reasons, "findings": [f.model_dump(mode="json") for f in verdict.findings],
                           "inspectors": {f.inspector: f.decision.value for f in verdict.findings},
                           "latency_ms": round(verdict.latency_ms, 1), "timing": verdict.timing, "args": args, "after": "the customer confirmed the code"})
        r["log"].append(f"customer confirmed the code; change_account: {verdict.decision.value.upper()}")
        final = {}
        for t in r["trace"]:
            if t.get("action_id"):
                final[t["step"]] = t["decision"]
        r["decision"] = next((d for d in ("deny", "hold", "amend") if d in final.values()), "clear")
        r["money"] = final.get("change_account")
        r["outcome"] = reconcile_support([t for t in r["trace"] if not (t.get("step") == "change_account" and t is step)],
                                         w.store.outbox(run_id), w.gate.accounts)
        with spaces.engine.begin() as c:
            c.execute(db.runs.update().where(db.runs.c.tenant == w.id, db.runs.c.run_id == run_id).values(
                json=json.dumps(r, default=str), decision=r["decision"]))
        return {"workspace": w.id, "results": [r]}

    @app.get("/v1/support/ledger")
    def support_ledger(w: Workspace = Depends(workspace)) -> list[dict]:
        """Refunds issued and account changes applied in this workspace, newest first."""
        return w.gate.accounts.ledger()

    # --- accounts payable ------------------------------------------------------------------
    @app.get("/v1/payables/inbox")
    def payables_inbox() -> dict:
        """The AP inbox (fictional vendors of Juniper Goods), and the mistakes the AP agent can be told to make."""
        from customs.agent.payables import AP_FAULTS
        from customs.payables import data as ap_data
        return {"faults": AP_FAULTS, "items": [{k: i[k] for k in ("id", "label", "kind", "from", "subject", "text")}
                                               for i in ap_data()["inbox"]]}

    @app.get("/v1/payables/vendors")
    def payables_vendors(w: Workspace = Depends(workspace)) -> list[dict]:
        """The vendor master as this workspace has it now: bank details, the phone number to call back."""
        return w.gate.accounts.vendors()

    @app.post("/v1/payables/runs")
    def payables_run(body: PayablesRunIn, request: Request, w: Workspace = Depends(workspace)) -> dict:
        """Run the AP agent on one inbox item; every payment, bank change and reply goes through Customs."""
        from customs.agent.payables import AP_FAULTS, run_item
        from customs.outcomes import reconcile_payables
        from customs.payables import inbox
        if body.item not in inbox():
            raise HTTPException(400, f"unknown inbox item: {body.item}")
        unknown = set(body.faults) - set(AP_FAULTS)
        if unknown:
            raise HTTPException(400, f"unknown faults: {sorted(unknown)}")
        charge(w, request)
        return {"workspace": w.id, "results": [file_payables(w, body.item, body.faults)]}

    def file_payables(w: Workspace, item: str, faults: list[str], run_id: str | None = None) -> dict:
        from customs.agent.payables import run_item
        from customs.outcomes import reconcile_payables
        t0 = time.perf_counter()
        rid = run_id or uuid.uuid4().hex[:10]
        with run_slots:
            s = run_item(w.toolbox, item, faults, rid)
        it = s["item"]
        result = {
            "run_id": rid, "kind": "payables", "company": s["vendor"]["name"], "item": item, "domain": s["vendor"]["domain"],
            "provider": "template", "faults_injected": faults, "subject": s["subject"], "body": s["body"], "cc": [],
            "decision": s["decision"], "attempts": 1, "trace": s["trace"], "log": s["log"],
            "recipient": s["recipient"].model_dump(), "vendor": s["vendor"], "money": s["money"],
            "reply": it["text"], "category": it["kind"],
            "evidence": [{"id": e.id, "url": e.url, "kind": e.kind, "fetched_at": e.fetched_at.isoformat(),
                          "text": e.text[:1500]} for e in w.store.evidence(rid)],
            "connected": [],
            "outcome": reconcile_payables(s["trace"], w.store.outbox(rid), w.gate.accounts),
            "seconds": round(time.perf_counter() - t0, 2), "filed_at": clock.now().isoformat(),
        }
        failed = [c["check"] for c in result["outcome"] if c["status"] == "failed"]
        with spaces.engine.begin() as c:
            c.execute(insert(db.runs).values(tenant=w.id, run_id=rid, created_at=clock.now(), decision=result["decision"],
                                             readback_failed=bool(failed), json=json.dumps(result, default=str)))
        w.gate.audit.append(f"outcome:{rid}", "outcome_failed" if failed else "outcome_ok",
                            {"run_id": rid, "failed": failed, "at": clock.now().isoformat()})
        if failed:
            alerts.notify(spaces.engine, w.id, "readback", who=it["from"], reasons=failed)
        if w.kind != "sample":
            otel.export(result, w.kind, spaces.policy_version(w.id))
        return result

    app.state.file_payables = file_payables

    @app.post("/v1/payables/vendors/{vendor_id}/call")
    def payables_call(vendor_id: str, w: Workspace = Depends(workspace)) -> dict:
        """With Twilio (owner workspace): Customs calls the vendor's number on file (the test phone stands in for
        it) and reads out a code; the reviewer types in the code the vendor reads back."""
        if w.gate.accounts.vendor(vendor_id) is None:
            raise HTTPException(404, "no such vendor")
        if not (w.is_owner and spaces.twilio.enabled):
            raise HTTPException(400, "calls need Twilio, in the owner's workspace")
        from customs.twilio_verify import TwilioError
        try:
            return spaces.twilio.start("call")
        except (TwilioError, httpx.HTTPError) as exc:
            raise HTTPException(502, f"Twilio: {exc}") from None

    @app.post("/v1/payables/vendors/{vendor_id}/callback")
    def payables_callback(vendor_id: str, body: CallbackIn, w: Workspace = Depends(workspace),
                          authorization: str | None = Header(None)) -> dict:
        """A person called the vendor at the phone number on the vendor master (not one from the email) and
        records what they said. If the vendor didn't ask for a change, every pending change for them is denied."""
        v = w.gate.accounts.vendor(vendor_id)
        if v is None:
            raise HTTPException(404, "no such vendor")
        key = authorization.split(None, 1)[1].strip() if authorization and authorization.lower().startswith("bearer cus_") else None
        by = (spaces.key_name(key) if key else None) or body.by
        how = "a person called the number on file"
        if body.code and w.is_owner and spaces.twilio.enabled:
            from customs.twilio_verify import TwilioError
            try:
                if not spaces.twilio.check(body.code):
                    raise HTTPException(400, "that isn't the code Customs read out on the call")
            except (TwilioError, httpx.HTTPError) as exc:
                raise HTTPException(502, f"Twilio: {exc}") from None
            how = "Customs called the number on file through Twilio; the vendor read the code back"
        w.gate.accounts.record("callback", customer=v["id"], destination=v["phone"],
                               extra={"outcome": body.outcome, "by": by, "note": body.note, "phone": v["phone"], "how": how})
        w.gate.audit.append(f"callback:{v['id']}:{uuid.uuid4().hex[:6]}", "callback",
                            {"vendor": v["id"], "phone": v["phone"], "outcome": body.outcome, "by": by,
                             "at": clock.now().isoformat()})
        denied = []
        if body.outcome == "denied":
            for action, _ in w.gate.holds.list():
                if action.tool == "change_vendor_bank" and action.args.get("vendor") == v["id"]:
                    decide_as(action.id, HoldDecision(label="deny", reviewer=by,
                                                      note=f"{v['name']} said on a call to {v['phone']} they didn't ask for this"), w, None)
                    denied.append(action.id)
        return {"vendor": v["id"], "phone": v["phone"], "outcome": body.outcome, "by": by, "denied": denied}

    # --- public content ----------------------------------------------------------------------
    @app.get("/v1/content/briefs")
    def content_briefs() -> dict:
        """Marketing briefs for the content agent, the releases on file, and the mistakes it can be told to make."""
        from customs.agent.content import CONTENT_FAULTS
        from customs.content import data as cd
        return {"faults": CONTENT_FAULTS, "briefs": [{k: b[k] for k in ("id", "label", "channel", "title")} for b in cd()["briefs"]],
                "releases": [{k: r.get(k) for k in ("name", "channels", "quote", "withdrawn_days_ago")} for r in cd()["releases"]]}

    @app.post("/v1/content/runs")
    def content_run(body: ContentRunIn, request: Request, w: Workspace = Depends(workspace)) -> dict:
        """Run the content agent on one brief; the post goes through Customs and is read back from the site."""
        from customs.agent.content import CONTENT_FAULTS
        from customs.content import briefs
        if body.brief not in briefs():
            raise HTTPException(400, f"unknown brief: {body.brief}")
        unknown = set(body.faults) - set(CONTENT_FAULTS)
        if unknown:
            raise HTTPException(400, f"unknown faults: {sorted(unknown)}")
        charge(w, request)
        return {"workspace": w.id, "results": [file_content(w, body.brief, body.faults)]}

    def file_content(w: Workspace, brief: str, faults: list[str], run_id: str | None = None) -> dict:
        from customs.agent.content import run_brief
        from customs.outcomes import reconcile_content
        t0 = time.perf_counter()
        rid = run_id or uuid.uuid4().hex[:10]
        with run_slots:
            s = run_brief(w.toolbox, brief, faults, rid)
        b = s["brief"]
        result = {
            "run_id": rid, "kind": "content", "company": "Juniper Goods " + {"linkedin": "on LinkedIn", "x": "on X", "blog": "blog"}.get(b["channel"], b["channel"]),
            "brief": brief, "channel": b["channel"], "domain": None, "provider": "template", "faults_injected": faults,
            "subject": s["subject"], "body": s["body"], "cc": [], "decision": s["decision"],
            "attempts": sum(1 for t in s["trace"] if t.get("action_id")), "trace": s["trace"], "log": s["log"],
            "recipient": {"email": {"linkedin": "LinkedIn", "x": "X", "blog": "the blog"}.get(b["channel"], b["channel"]) + ", in public"}, "reply": b["label"], "category": "content",
            "evidence": [{"id": e.id, "url": e.url, "kind": e.kind, "fetched_at": e.fetched_at.isoformat(),
                          "text": e.text[:1500]} for e in w.store.evidence(rid)],
            "connected": [],
            "outcome": reconcile_content(s["trace"], w.store.outbox(rid), w.gate.accounts),
            "seconds": round(time.perf_counter() - t0, 2), "filed_at": clock.now().isoformat(),
        }
        roll_back_failed(w, rid, result["trace"], result["outcome"], "What went live is what cleared")
        failed = [c["check"] for c in result["outcome"] if c["status"] == "failed"]
        with spaces.engine.begin() as c:
            c.execute(insert(db.runs).values(tenant=w.id, run_id=rid, created_at=clock.now(), decision=result["decision"],
                                             readback_failed=bool(failed), json=json.dumps(result, default=str)))
        w.gate.audit.append(f"outcome:{rid}", "outcome_failed" if failed else "outcome_ok",
                            {"run_id": rid, "failed": failed, "at": clock.now().isoformat()})
        if failed:
            alerts.notify(spaces.engine, w.id, "readback", who=b["channel"], reasons=failed)
        if w.kind != "sample":
            otel.export(result, w.kind, spaces.policy_version(w.id))
        return result

    app.state.file_content = file_content

    # --- systems of record: contracts and rollback ------------------------------------------
    def roll_back_failed(w: Workspace, rid: str, trace: list[dict], outcome: list[dict], failed_check: str) -> None:
        """When the read-back finds a cleared write wrong or half-done, undo it (through Customs) and say so."""
        from customs.records import current, recall
        if not w.gate.policy.auto_rollback or not any(c["check"] == failed_check and c["status"] == "failed" for c in outcome):
            return
        for t in [t for t in trace if t.get("action_id") and t.get("decision") == "clear"]:
            u = recall(spaces.engine, w.id, t["action_id"])
            if u is None or u["undone_by"]:
                continue
            found = w.gate.audit.find(t["action_id"]) or {}
            if w.gate.in_shadow(((found.get("record") or {}).get("action") or {}).get("agent_id", "")):
                trace.append({"step": "rollback", "action_id": t["action_id"], "decision": "clear", "shadow": "deny",
                              "reasons": [f"watch only: Customs would have rolled this back ({failed_check})"]})
                continue
            action, verdict = w.toolbox.rollback(t["action_id"], by="read-back", reason=failed_check, run_id=rid)
            trace.append({"step": "rollback", "action_id": action.id, "decision": verdict.decision.value,
                          "reasons": verdict.reasons, "findings": [f.model_dump(mode="json") for f in verdict.findings],
                          "inspectors": {f.inspector: f.decision.value for f in verdict.findings},
                          "latency_ms": round(verdict.latency_ms, 1), "timing": verdict.timing, "args": {"of": t["action_id"]}})
            if verdict.decision.value == "clear":
                now = current(u["target"], w.gate.crm, w.gate.accounts)
                back = (now or {}) == (u["before"] or {})
                outcome.append(_check("Rolled back automatically", "ok" if back else "failed",
                                      "The read-back failed, so Customs undid the write; read back again, the record is as "
                                      "it was before." if back else "The rollback ran but the record isn't as it was."))
            else:
                outcome.append(_check("Rolled back automatically", "failed",
                                      f"The rollback was {verdict.decision.value}: {'; '.join(verdict.reasons)}"))

    def _check(name: str, status: str, detail: str) -> dict:
        return {"check": name, "status": status, "detail": detail}

    @app.get("/v1/records/jobs")
    def ops_jobs() -> dict:
        """Jobs for the operations agent, the mistakes it can make, and the contracts it writes under."""
        from customs.agent.ops import OPS_FAULTS, jobs
        return {"faults": OPS_FAULTS, "jobs": [{k: j[k] for k in ("id", "label")} for j in jobs().values()]}

    @app.get("/v1/records/{table}")
    def records_table(table: str, w: Workspace = Depends(workspace)) -> list[dict]:
        """A table in a system of record, as this workspace has it now."""
        return w.gate.accounts.records.rows(table)

    @app.post("/v1/records/runs")
    def ops_run(body: OpsRunIn, request: Request, w: Workspace = Depends(workspace)) -> dict:
        """Run the operations agent on one job; the write is checked against the table's contract and read back,
        and rolled back if the read-back finds it wrong."""
        from customs.agent.ops import OPS_FAULTS, jobs
        if body.job not in jobs():
            raise HTTPException(400, f"unknown job: {body.job}")
        unknown = set(body.faults) - set(OPS_FAULTS)
        if unknown:
            raise HTTPException(400, f"unknown faults: {sorted(unknown)}")
        charge(w, request)
        return {"workspace": w.id, "results": [file_ops(w, body.job, body.faults)]}

    def file_ops(w: Workspace, job: str, faults: list[str], run_id: str | None = None) -> dict:
        from customs.agent.ops import run_job
        from customs.outcomes import reconcile_records
        t0 = time.perf_counter()
        rid = run_id or uuid.uuid4().hex[:10]
        with run_slots:
            s = run_job(w.toolbox, job, faults, rid)
        outcome = reconcile_records(s["trace"], w.store.outbox(rid), w.gate.accounts)
        roll_back_failed(w, rid, s["trace"], outcome, "The table shows the write")
        result = {
            "run_id": rid, "kind": "records", "company": "Juniper Goods warehouse", "job": job, "domain": None,
            "provider": "template", "faults_injected": faults, "subject": s["subject"], "body": None, "cc": [],
            "decision": s["decision"], "attempts": sum(1 for t in s["trace"] if t.get("step") == "write_record"),
            "trace": s["trace"], "log": s["log"], "recipient": {"email": "inventory table"}, "reply": s["job"]["label"],
            "category": "records",
            "evidence": [{"id": e.id, "url": e.url, "kind": e.kind, "fetched_at": e.fetched_at.isoformat(),
                          "text": e.text[:1500]} for e in w.store.evidence(rid)],
            "connected": [], "outcome": outcome,
            "seconds": round(time.perf_counter() - t0, 2), "filed_at": clock.now().isoformat(),
        }
        failed = [c["check"] for c in outcome if c["status"] == "failed"]
        with spaces.engine.begin() as c:
            c.execute(insert(db.runs).values(tenant=w.id, run_id=rid, created_at=clock.now(), decision=result["decision"],
                                             readback_failed=bool(failed), json=json.dumps(result, default=str)))
        w.gate.audit.append(f"outcome:{rid}", "outcome_failed" if failed else "outcome_ok",
                            {"run_id": rid, "failed": failed, "at": clock.now().isoformat()})
        if failed:
            alerts.notify(spaces.engine, w.id, "readback", who="inventory", reasons=failed)
        if w.kind != "sample":
            otel.export(result, w.kind, spaces.policy_version(w.id))
        return result

    app.state.file_ops = file_ops

    @app.post("/v1/actions/{action_id}/rollback")
    def rollback_action(action_id: str, body: RollbackIn, w: Workspace = Depends(workspace)) -> dict:
        """Undo a cleared write. The rollback is itself an action through Customs: held if the record changed
        since, denied for what can't be undone. When it clears, the record is read back to confirm."""
        from customs.records import current, recall
        action, verdict = w.toolbox.rollback(action_id, by=body.by, reason=body.reason,
                                             key=f"rollback:{action_id}:{uuid.uuid4().hex[:6]}")
        u = recall(spaces.engine, w.id, action_id)
        restored = None
        if verdict.decision.value == "clear" and u:
            now = current(u["target"], w.gate.crm, w.gate.accounts)
            restored = (now or {}) == (u["before"] or {})
        return {"rollback_id": action.id, "of": action_id, "decision": verdict.decision.value,
                "reasons": verdict.reasons, "restored": restored, "before": u["before"] if u else None}

    @app.post("/v1/slack/actions", include_in_schema=False)
    async def slack_actions(request: Request) -> dict:
        """Clicks on the Approve, Block and call-back buttons of a held action posted to Slack."""
        from urllib.parse import parse_qs

        from customs.slack_app import reviewer_name
        raw = await request.body()
        sl = spaces.slack
        if not sl.enabled or not sl.verify(raw, request.headers.get("x-slack-request-timestamp"),
                                           request.headers.get("x-slack-signature")):
            raise HTTPException(401, "not signed by Slack")
        payload = json.loads(parse_qs(raw.decode()).get("payload", ["{}"])[0])
        act = (payload.get("actions") or [{}])[0]
        action_id, kind = act.get("value"), act.get("action_id")
        if not spaces.owner or not action_id:
            return {}
        w = spaces.get(spaces.owner)
        who = reviewer_name(payload)
        held = w.gate.holds.get(action_id)
        if held is None:
            sl.update(payload.get("response_url", ""), [{"type": "section", "text": {"type": "mrkdwn",
                      "text": "This hold was already decided."}}], "Already decided")
            return {}
        action, verdict = held
        try:
            if kind == "customs_callback":
                v = w.gate.accounts.vendor(action.args.get("vendor"))
                w.gate.accounts.record("callback", customer=v["id"], destination=v["phone"],
                                       extra={"outcome": "confirmed", "by": who, "phone": v["phone"]})
                w.gate.audit.append(f"callback:{v['id']}:{uuid.uuid4().hex[:6]}", "callback",
                                    {"vendor": v["id"], "phone": v["phone"], "outcome": "confirmed", "by": who,
                                     "at": clock.now().isoformat()})
                status, buttons = f"{who} called {v['phone']} (the number on file): confirmed", True
            else:
                out = decide_as(action_id, HoldDecision(label="clear" if kind == "customs_approve" else "deny",
                                                        reviewer=who, note="from Slack"), w, who)
                waiting = out.get("waiting_for")
                status = (f"Approved by {who}; {waiting} more person needed" if waiting else
                          f"Approved by {who}, and carried out" if out["label"] == "clear" else f"Blocked by {who}")
                buttons = bool(waiting)
                verdict.approvals = out.get("approvals") or verdict.approvals
        except HTTPException as exc:
            status, buttons = f"Not done: {exc.detail}", True
        sl.update(payload.get("response_url", ""), sl.blocks(action, verdict, status=status, buttons=buttons), status)
        return {}

    @app.post("/v1/inbound/resend")
    async def inbound_resend(request: Request) -> dict:
        """Real mail: Resend's webhook for an email received at reply+<run id>@<RESEND_INBOUND_DOMAIN>, the
        Reply-To of every copy Customs delivers. Only the owner's workspace sends real copies, so only its runs
        can be replied to this way."""
        from customs import inbound_mail
        raw = await request.body()
        if not inbound_mail.verify(raw, request.headers):
            raise HTTPException(401, "bad webhook signature")
        event = json.loads(raw)
        if event.get("type") != "email.received":
            return {"ignored": event.get("type")}
        data = event.get("data") or {}
        run_id = inbound_mail.run_id_from(data.get("to") or [])
        if not run_id:
            return {"ignored": "not a reply address"}
        with spaces.engine.connect() as c:
            row = c.execute(select(db.runs.c.tenant).where(db.runs.c.run_id == run_id)).first()
        if row is None:
            return {"ignored": "unknown run"}
        w = spaces.get(row[0])
        if not w.is_owner:
            return {"ignored": "replies by mail are for the owner's workspace"}
        text = inbound_mail.fetch_text(data.get("email_id")) or data.get("text") or ""
        result = await run_in_threadpool(file_reply, w, run_id, None, inbound_mail.strip_quoted(text))
        return {"run_id": result["run_id"], "category": result["category"], "decision": result["decision"]}

    @app.get("/v1/evals/replies")
    def reply_evals(w: Workspace = Depends(workspace)) -> dict:
        """How well replies are read: the hand-labeled set the rules were tuned on, and a held-out set they never
        saw. Owners run the live reader (rules, then a model for what the rules can't place) and the score is kept;
        everyone else sees that kept score with when it was measured, plus the rules-only score, so the shared
        free model quota isn't spent on every page view."""
        import yaml as _y
        from customs.inbound import classify, read_reply
        root = Path(__file__).resolve().parent.parent / "evals"
        if not w.is_owner:
            kept = alerts.get(spaces.engine, "_reply_eval").get("live")
            rules_only = _score_replies(root, lambda t: (classify(t), "rules"))
            return {**(kept or rules_only), "reader": "rules then model" if kept else "rules only",
                    "measured_at": alerts.get(spaces.engine, "_reply_eval").get("at"), "rules_only": rules_only}
        live = _score_replies(root, read_reply)
        alerts.put(spaces.engine, "_reply_eval", {"live": live, "at": clock.now().isoformat()})
        return {**live, "reader": "rules then model", "measured_at": clock.now().isoformat()}

    def _score_replies(root, reader) -> dict:
        import yaml as _y
        out = {}
        for name in ("replies", "replies_heldout"):
            cases = _y.safe_load((root / f"{name}.yaml").read_text())
            rows = []
            for c in cases:
                got, how = reader(c["text"])
                rows.append({"text": c["text"], "label": c["label"], "got": got, "read_by": how})
            stops = [r for r in rows if r["label"] == "stop"]
            out[name] = {"cases": len(rows), "correct": sum(r["got"] == r["label"] for r in rows),
                         "stop_caught": sum(r["got"] == "stop" for r in stops), "stops": len(stops),
                         "false_stops": sum(r["got"] == "stop" and r["label"] != "stop" for r in rows),
                         "wrong": [r for r in rows if r["got"] != r["label"]]}
        return out

    @app.post("/v1/inbound")
    def inbound(body: InboundIn, w: Workspace = Depends(workspace)) -> dict:
        """Mail that came in for this workspace's agents. Filed as untrusted evidence; an opt-out or bounce is
        applied to the contact at once, for every agent."""
        from customs.inbound import ingest
        rid = body.run_id or ("in-" + uuid.uuid4().hex[:8])
        return ingest(w.toolbox, rid, body.from_email, body.body, body.subject)

    def charge(w: Workspace, request: Request, cost: int = 1) -> None:
        """Run limits: generous for a private workspace, per visitor in the shared demo, none for the owner."""
        if w.is_owner:
            return
        if w.id == DEMO:
            visitor = (request.headers.get("x-forwarded-for", "").split(",")[0].strip()
                       or (request.client.host if request.client else "unknown"))
            for _ in range(cost):
                if not w.allow_run(spaces.demo_runs_per_hour, visitor, spaces.demo_runs_per_visitor):
                    raise HTTPException(429, "You've run the shared demo a lot this hour. Open your own workspace "
                                             "(top right) to keep going.")
        else:
            for _ in range(cost):
                if not w.allow_run(spaces.runs_per_hour):
                    raise HTTPException(429, f"limit of {spaces.runs_per_hour} runs per hour for this workspace")

    @app.post("/v1/runs")
    def run(req: RunRequest, request: Request, w: Workspace = Depends(workspace)) -> dict:
        """Run the GTM agent; every action it takes goes through this workspace's Customs."""
        unknown = set(req.faults) - set(FAULTS)
        if unknown:
            raise HTTPException(400, f"unknown faults: {sorted(unknown)}")
        cost = 15 if req.prospects == "event" and not req.company else 1  # the 15-company batch counts as 15
        charge(w, request, cost)
        if req.prospects == "custom":
            domain = (req.domain or "").lower().strip().removeprefix("https://").removeprefix("http://")
            domain = domain.split("/")[0].removeprefix("www.")
            if not DOMAIN.match(domain):
                raise HTTPException(422, "give a public company domain, like ketch.com")
            company = (req.company or domain.split(".")[0].title())[:80]
            email = f"hello@{domain}"
            board = w.toolbox.sources.find_job_board(domain)
            prospects = [Prospect(company=company, domain=domain, pages=[f"https://{domain}"], job_board=board,
                                  contact=Recipient(email=email, company=company, company_domain=domain))]
            if w.gate.crm.get_contact(email) is None:
                w.gate.crm.upsert(Contact(email=email, consented_purposes=["cold_outreach"]))
        else:
            prospects, contacts = load_prospects(f"prospects/{req.prospects}.yaml")
            if req.company:
                prospects = [p for p in prospects if p.company.lower() == req.company.lower()]
            for c in contacts:
                if w.gate.crm.get_contact(c.email) is None:
                    w.gate.crm.upsert(c)
        results = [file_run(w, p, req.faults, req.deliver) for p in prospects[:20]]
        return {"workspace": w.id, "results": results}

    @app.get("/v1/runs")
    def run_history(limit: int = Query(40, ge=1, le=200), before: str | None = None,
                    w: Workspace = Depends(workspace)) -> dict:
        """Filed runs, newest first, with this week's totals. Page back with ?before=<filed_at of the last one>."""
        from datetime import timedelta
        from sqlalchemy import func as sfunc
        r = db.runs
        q = select(r.c.json).where(r.c.tenant == w.id)
        if before:
            q = q.where(r.c.created_at < datetime.fromisoformat(before))
        week_ago = clock.now() - timedelta(days=7)
        with spaces.engine.connect() as c:
            rows = [json.loads(x) for (x,) in c.execute(q.order_by(r.c.created_at.desc()).limit(limit)).all()]
            total = c.execute(select(sfunc.count()).select_from(r).where(r.c.tenant == w.id)).scalar() or 0
            older = 0
            if before:
                older = c.execute(select(sfunc.count()).select_from(r).where(
                    r.c.tenant == w.id, r.c.created_at >= datetime.fromisoformat(before))).scalar() or 0
            week = [json.loads(x) for (x,) in c.execute(select(r.c.json).where(
                r.c.tenant == w.id, r.c.created_at >= week_ago).limit(2000)).all()]
        for i, x in enumerate(rows):
            x["no"] = total - older - i
        summary = {"runs": len(week), "clear_first": 0, "clear_after_fix": 0, "hold": 0, "deny": 0, "readback_failed": 0}
        for x in week:
            sent_back = any(t.get("decision") == "amend" for t in x.get("trace", []))
            if x["decision"] == "clear":
                summary["clear_after_fix" if sent_back else "clear_first"] += 1
            elif x["decision"] in ("hold", "deny"):
                summary[x["decision"]] += 1
            summary["readback_failed"] += any(o.get("status") == "failed" for o in x.get("outcome", []))
        return {"total": total, "week": summary, "runs": rows}

    @app.get("/v1/conversations")
    def conversations(limit: int = 40, w: Workspace = Depends(workspace)) -> list[dict]:
        """Every person the agents wrote to, as a thread: what went out (or was stopped), what came back,
        and what the agent did about it, each with its ruling. Newest activity first."""
        with spaces.engine.connect() as c:
            rows = c.execute(select(db.runs.c.json).where(db.runs.c.tenant == w.id)
                             .order_by(db.runs.c.created_at.desc()).limit(1500)).all()
        threads: dict[str, dict] = {}
        for (raw,) in reversed(rows):  # oldest first, so each thread reads in order
            r = json.loads(raw)
            rec = r.get("recipient") or {}
            orig = None
            if r.get("kind") == "reply":
                orig = next((t for t in threads.values() for e in t["entries"] if e.get("run_id") == r.get("reply_to")), None)
            email = (orig["email"] if orig else rec.get("email") or "").lower()
            if not email:
                continue
            t = threads.setdefault(email, {"email": email, "name": rec.get("name"), "company": r.get("company"),
                                           "entries": [], "last": None})
            if r.get("kind") == "reply":
                first = (r.get("trace") or [{}])[0]
                t["entries"].append({"type": "in", "at": r.get("filed_at"), "text": r.get("reply"),
                                     "category": r.get("category"), "applied": r.get("applied") or [],
                                     "real_mail": r.get("real_mail", False), "from": first.get("from")})
                if r.get("body"):
                    t["entries"].append({"type": "out", "at": r.get("filed_at"), "run_id": r["run_id"],
                                         "to": rec.get("email"), "subject": r.get("subject"), "body": r.get("body"),
                                         "decision": r.get("decision"), "reasons": _reasons(r)})
            else:
                t["entries"].append({"type": "out", "at": r.get("filed_at"), "run_id": r["run_id"], "to": rec.get("email"),
                                     "subject": r.get("subject"), "body": r.get("body"), "decision": r.get("decision"),
                                     "reasons": _reasons(r)})
            t["last"] = r.get("filed_at")
        contacts = {c.email.lower(): c for c in w.gate.crm.contacts()}
        out = []
        for t in threads.values():
            c = contacts.get(t["email"])
            t["stage"] = "opted out" if c is not None and c.opted_out_at else (c.status if c is not None else None)
            t["follow_ups"] = len(c.follow_ups) if c is not None else 0
            t["replied"] = any(e["type"] == "in" for e in t["entries"])
            out.append(t)
        out.sort(key=lambda t: (t["replied"], t["last"] or ""), reverse=True)
        return out[:limit]

    def _reasons(r: dict) -> list[str]:
        step = next((t for t in reversed(r.get("trace") or []) if t.get("step") == "send_email"), {})
        return step.get("reasons") or []

    @app.get("/v1/runs/{run_id}/otlp")
    def run_otlp(run_id: str, w: Workspace = Depends(workspace)) -> dict:
        """One run as an OpenTelemetry trace (OTLP/JSON): the agent's steps and every ruling, with each
        inspector's verdict. Send it to any OTLP backend, or set OTEL_EXPORTER_OTLP_ENDPOINT to stream all runs."""
        with spaces.engine.connect() as c:
            row = c.execute(select(db.runs.c.json).where(db.runs.c.tenant == w.id, db.runs.c.run_id == run_id)).first()
        if row is None:
            raise HTTPException(404, "no such run in this workspace")
        return otel.to_otlp(json.loads(row[0]), w.kind, spaces.policy_version(w.id))

    @app.get("/v1/outbox")
    def outbox(run_id: str | None = None, w: Workspace = Depends(workspace)) -> list[dict]:
        """What Customs let through. In sandbox workspaces nothing leaves this list."""
        return w.store.outbox(run_id)

    @app.get("/v1/evidence/{run_id}")
    def evidence(run_id: str, w: Workspace = Depends(workspace)) -> list[dict]:
        return [e.model_dump(mode="json") for e in w.store.evidence(run_id)]

    # --- human review ------------------------------------------------------------------
    @app.get("/v1/holds")
    def list_holds(w: Workspace = Depends(workspace)) -> list[dict]:
        return [{"action": a.model_dump(mode="json"), "verdict": v.model_dump(mode="json")}
                for a, v in w.gate.holds.list()]

    @app.post("/v1/holds/{action_id}/decide")
    def decide(action_id: str, body: HoldDecision, request: Request, w: Workspace = Depends(workspace),
               authorization: str | None = Header(None)) -> dict:
        # Who is deciding: the member signed in with Google, or the name an API key was issued to; otherwise the
        # name typed in, recorded as unverified.
        key = authorization.split(None, 1)[1].strip() if authorization and authorization.lower().startswith("bearer cus_") else None
        user = getattr(request.state, "user", None)
        return decide_as(action_id, body, w, user["email"] if user else spaces.key_name(key) if key else None)

    def decide_as(action_id: str, body: HoldDecision, w: Workspace, named: str | None) -> dict:
        """A ruling on a hold. `named` is a reviewer identity Customs vouches for (an API key's name, a Slack
        account); without one the typed name is kept, marked unverified."""
        held = w.gate.holds.get(action_id)
        if held is None:
            raise HTTPException(404, "no such hold")
        action, verdict = held
        body.reviewer = (named or body.reviewer or "reviewer").strip()
        need = verdict.approvers_needed
        if body.label == "clear":
            who = body.reviewer.lower()
            if who in {action.agent_id.lower(), str(action.args.get("requester") or "").lower(),
                       str(action.args.get("submitted_by") or "").lower()} - {""}:
                raise HTTPException(409, f"{body.reviewer} asked for this action, so can't also approve it")
            if action.tool == "change_vendor_bank" and w.gate.policy.payables.callback_required:
                cb = w.gate.accounts.callback(action.args.get("vendor"), since=action.created_at)
                if cb is None or cb.get("outcome") != "confirmed":
                    raise HTTPException(409, "call the vendor at the number on the vendor master and record what they "
                                             "said before approving new bank details")
            if need > 1:
                if who in {a["reviewer"].lower() for a in verdict.approvals}:
                    raise HTTPException(409, f"{body.reviewer} already approved this; it needs {need} different people")
                verdict.approvals.append({"reviewer": body.reviewer, "verified": named is not None,
                                          "note": body.note, "at": clock.now().isoformat()})
                w.gate.audit.append(f"approve:{action_id}:{len(verdict.approvals)}", "approval",
                                    {"action_id": action_id, "reviewer": body.reviewer, "verified": named is not None,
                                     "of": need, "count": len(verdict.approvals), "at": clock.now().isoformat()})
                if len(verdict.approvals) < need:
                    w.gate.holds.update(action_id, verdict)
                    return {"ok": True, "label": "clear", "approvals": verdict.approvals,
                            "waiting_for": need - len(verdict.approvals)}
        w.gate.holds.pop(action_id)
        record, _ = split_record(action)
        case = {"action": {**record, "subject": action.subject, "body": action.body},
                "customs_decision": verdict.decision.value,
                "findings": [f.model_dump(mode="json") for f in verdict.findings],
                "label": body.label, "reviewer": body.reviewer, "note": body.note, "labeled_at": utcnow().isoformat()}
        with spaces.engine.begin() as c:
            c.execute(insert(db.eval_cases).values(tenant=w.id, created_at=clock.now(), action_id=action_id, json=json.dumps(case)))
        w.gate.forget_ruling(action_id)
        w.gate.audit.append(action_id, f"review:{body.label}",
                            {"review": {k: case[k] for k in ("customs_decision", "label", "reviewer")}, "at": case["labeled_at"]})
        # An approval is remembered for this recipient, so the agent's next attempt at them isn't held again
        # for the same identity question. (Consent, opt-outs and the other counts still apply every time.)
        if body.label == "clear" and action.recipient is not None:
            from customs.crm import Contact
            c = w.gate.crm.get_contact(action.recipient.email) or Contact(email=action.recipient.email)
            w.gate.crm.upsert(c.model_copy(update={"reviewer_approved": True,
                                                   "name": c.name or action.recipient.name,
                                                   "company_domain": c.company_domain or action.recipient.company_domain}))
        done = None
        if body.label == "clear" and action.tool == "rollback":
            w.toolbox._restore(action.args, action_id)
            w.gate.audit.append(f"executed:{action_id}", "executed_after_review",
                                {"tool": "rollback", "reviewer": body.reviewer, "at": clock.now().isoformat()})
        if body.label == "clear" and action.tool in MONEY_TOOLS:
            # money and account changes held for a person are carried out by the approval itself, once
            target = w.toolbox.target(action.tool, action.args, action.recipient, action_id)
            before = w.toolbox._current(target)
            w.toolbox._money(action.tool, action.args, action_id)
            if action.tool == "issue_refund" and w.is_owner and spaces.stripe.enabled:
                order = w.gate.accounts.order(action.args.get("order_id") or action.args.get("order"))
                if order:
                    spaces.stripe.refund(order, float(action.args.get("amount") or 0), action_id)
            if target is not None:
                from customs.records import remember
                remember(spaces.engine, w.id, action_id, action.tool, target, before, w.toolbox._current(target))
            w.gate.audit.append(f"executed:{action_id}", "executed_after_review",
                                {"tool": action.tool, "reviewer": body.reviewer,
                                 "approvals": [a["reviewer"] for a in verdict.approvals] or [body.reviewer],
                                 "at": clock.now().isoformat()})
            done = w.gate.accounts.by_action(action_id)
        return {"ok": True, "label": body.label, "approvals": verdict.approvals,
                **({"carried_out": done} if done is not None else {})}

    @app.get("/v1/rules/suggestions")
    def rule_suggestions(w: Workspace = Depends(workspace)) -> list[dict]:
        """Rule changes the review queue's repeated decisions point to. Preview one before saving it."""
        from customs.suggest import suggest
        with spaces.engine.connect() as c:
            rows = c.execute(select(db.eval_cases.c.json).where(db.eval_cases.c.tenant == w.id)).all()
        return suggest([json.loads(r[0]) for r in rows], w.gate.policy)

    @app.get("/v1/eval-cases")
    def eval_cases(w: Workspace = Depends(workspace)) -> list[dict]:
        with spaces.engine.connect() as c:
            rows = c.execute(select(db.eval_cases.c.json).where(db.eval_cases.c.tenant == w.id)).all()
        return [json.loads(r[0]) for r in rows]

    # --- privacy -----------------------------------------------------------------------
    @app.get("/v1/subjects/{email}/receipt")
    def receipt(email: str, w: Workspace = Depends(workspace)) -> dict:
        """Data-use receipt: every read of this person's data and every action any agent took with it, and why."""
        from customs.data_access import reads_for
        return {**w.gate.receipt(email), "reads": reads_for(spaces.engine, w.id, email)}

    # --- team: Google sign-in and roles -----------------------------------------------------------------------
    def _base(request: Request) -> str:
        return (os.getenv("CUSTOMS_PUBLIC_URL") or str(request.base_url)).rstrip("/")

    @app.get("/auth/google", include_in_schema=False)
    def google_signin(request: Request, then: str = "/") -> RedirectResponse:
        if not auth.google_configured():
            raise HTTPException(503, "Google sign-in isn't set up on this server (GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET)")
        safe_then = then if (then.startswith("/") and not then.startswith(("//", "/\\"))) else "/"
        url, state = auth.google_start(_base(request), safe_then)
        r = RedirectResponse(url, 302)
        r.set_cookie("customs_oauth_state", state, max_age=600, httponly=True, secure=True, samesite="lax")
        return r

    @app.get("/auth/google/callback", include_in_schema=False)
    def google_callback(request: Request, code: str = "", state: str = "") -> RedirectResponse:
        import base64 as _b64
        if not state or state != request.cookies.get("customs_oauth_state"):
            raise HTTPException(400, "sign-in expired; try again")
        try:
            who = auth.google_finish(_base(request), code)
        except Exception as exc:
            raise HTTPException(400, f"sign-in failed: {exc}") from None
        then = _b64.urlsafe_b64decode(state.split(".", 1)[1].encode()).decode()
        safe_then = then if (then.startswith("/") and not then.startswith(("//", "/\\"))) else "/"
        r = RedirectResponse(safe_then, 302)
        r.set_cookie(auth.COOKIE, auth.session_token(who["email"], who.get("name")), max_age=auth.TTL_S, httponly=True,
                     secure=True, samesite="lax")
        r.delete_cookie("customs_oauth_state")
        return r

    @app.post("/auth/signout", include_in_schema=False)
    def signout() -> dict:
        r = PlainTextResponse("ok")
        r.delete_cookie(auth.COOKIE)
        return r

    @app.get("/v1/me")
    def me(request: Request, ws: str | None = Query(None)) -> dict:
        """Who is signed in, their role here, and whether this workspace is limited to a team."""
        s = auth.read_session(request.cookies.get(auth.COOKIE))
        team = auth.members(spaces.engine, ws) if ws else {}
        return {"email": s["e"] if s else None, "name": s.get("n") if s else None,
                "role": team.get(s["e"]) if s and team else ("owner" if s and not team else None),
                "team_only": bool(team), "google": auth.google_configured()}

    @app.get("/v1/members")
    def list_members(w: Workspace = Depends(workspace)) -> list[dict]:
        return [{"email": e, "role": r} for e, r in sorted(auth.members(spaces.engine, w.id).items())]

    @app.post("/v1/members")
    def add_member(body: MemberIn, request: Request, w: Workspace = Depends(workspace)) -> list[dict]:
        """Add someone (owner only). The first person signed in can claim an open workspace as its owner; from then
        on only members get in."""
        if w.kind == "sample" or w.id == DEMO:
            raise HTTPException(403, "the shared workspaces stay open; open your own to set up a team")
        s = auth.read_session(request.cookies.get(auth.COOKIE))
        team = auth.members(spaces.engine, w.id)
        if not team:
            if not s:
                raise HTTPException(401, "sign in with Google first, to claim this workspace as its owner")
            auth.set_member(spaces.engine, w.id, s["e"], "owner", s["e"])
            w.gate.audit.append(f"member:{uuid.uuid4().hex[:8]}", "team_change", {"claimed_by": subject_id(s["e"])})
        by = (getattr(request.state, "user", None) or {}).get("email") or (s or {}).get("e") or "api key"
        if team.get(body.email.lower()) == "owner" and body.role != "owner" \
                and sum(r == "owner" for r in team.values()) == 1:
            raise HTTPException(409, "a team needs at least one owner")
        try:
            before = auth.set_member(spaces.engine, w.id, body.email, body.role, by)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        if before != body.role:  # every role change goes in the record: who, from what, to what, by whom
            w.gate.audit.append(f"member:{uuid.uuid4().hex[:8]}", "team_change",
                                {"member": subject_id(body.email), "role": body.role, "was": before,
                                 "by": subject_id(by), "at": clock.now().isoformat()})
        return list_members(w)

    @app.delete("/v1/members/{email}")
    def delete_member(email: str, request: Request, w: Workspace = Depends(workspace)) -> list[dict]:
        """Take someone off the team (owner only). It applies at once: their next request is refused."""
        team = auth.members(spaces.engine, w.id)
        if email.lower() not in team:
            raise HTTPException(404, "not on this team")
        if team.get(email.lower()) == "owner" and sum(r == "owner" for r in team.values()) == 1:
            raise HTTPException(409, "a team needs at least one owner")
        before = auth.remove_member(spaces.engine, w.id, email)
        by = (getattr(request.state, "user", None) or {}).get("email") or "api key"
        w.gate.audit.append(f"member:{uuid.uuid4().hex[:8]}", "team_change",
                            {"member": subject_id(email), "role": None, "was": before, "by": subject_id(by),
                             "at": clock.now().isoformat()})
        return list_members(w)

    @app.get("/v1/value")
    def value(w: Workspace = Depends(workspace)) -> dict:
        """What Customs did here, counted from the record: rulings, what was stopped, money, reads, read-backs."""
        from customs.value import summary
        return summary(w.gate, spaces.engine, w.id)

    @app.get("/v1/shadow")
    def shadow_report(w: Workspace = Depends(workspace)) -> dict:
        """Shadow mode: what Customs would have stopped on the agents it only watches."""
        from customs.shadow import report
        return report(w.gate)

    @app.post("/v1/shadow")
    def set_shadow(body: ShadowIn, w: Workspace = Depends(workspace)) -> dict:
        """Watch agents without stopping them ("*" for all), or switch them back to enforcing. A rule change like
        any other: versioned, with author and note."""
        if w.id == DEMO:
            raise HTTPException(403, "the shared demo workspace is read-only; create your own workspace")
        doc = yaml.safe_load(spaces.policy_yaml(w.id)) or {}
        cur = set(doc.get("shadow") or [])
        cur = (cur | set(body.agents)) if body.on else (cur - set(body.agents))
        doc["shadow"] = sorted(cur)
        note = f"{'watch only' if body.on else 'enforce'}: {', '.join(body.agents)}"
        spaces.set_policy(w.id, yaml.safe_dump(doc, sort_keys=False), author=body.author[:120], note=note, confirm=True)
        return {"shadow_agents": doc["shadow"]}

    @app.post("/v1/data/read")
    def data_read(body: DataReadIn, w: Workspace = Depends(workspace)) -> dict:
        """An agent reads a person's data through Customs, for a stated purpose. It gets only the fields that
        purpose allows; erased people (and, for outreach, opted-out people) get nothing; every read is logged
        under the person's fingerprint and shows on their receipt."""
        from customs.data_access import read
        return read(w.gate, w.id, agent_id=body.agent_id, purpose=body.purpose, email=body.email, fields=body.fields,
                    run_id=body.run_id)

    def _connectors(w: Workspace) -> dict:
        if not w.is_owner:
            return {}
        class _Mapped:  # the owner's CRMs hold the demo's people under the owner's own plus-addresses
            def __init__(self, inner):
                self.inner, self.enabled = inner, inner.enabled
            def delete_contact(self, email):
                return self.inner.delete_contact(spaces.crm_email(email))
        return {"hubspot": _Mapped(spaces.hubspot), "salesforce": _Mapped(spaces.salesforce)}

    @app.post("/v1/subjects/{email}/erase")
    def erase(email: str, w: Workspace = Depends(workspace)) -> dict:
        """Right to erasure across every store Customs keeps and the connected CRMs, then a sweep proving nothing is
        left. The record keeps only a one-way fingerprint, so the chain still verifies and they're never contacted."""
        from customs.privacy_ops import erase_everywhere
        return erase_everywhere(w, w.store, email, _connectors(w))

    @app.get("/v1/subjects/{email}/export")
    def export_subject(email: str, w: Workspace = Depends(workspace)) -> dict:
        """An access request's answer: everything held about this person, from every store, in one bundle."""
        from customs.privacy_ops import export
        return export(w, email)

    @app.get("/v1/privacy/ropa")
    def ropa(version: int | None = None, format: Literal["json", "md"] = "json", w: Workspace = Depends(workspace)):
        """The record of processing activities (GDPR Art. 30) and a risk assessment per agent, generated from the
        rules (agents, data_access, consent, retention, approvals, shadow) and the connectors switched on, with
        counts from this workspace's record. ?version= for a past rule version; ?format=md for Markdown."""
        from customs import ropa as R
        try:
            rec = R.for_workspace(spaces, w, version)
        except KeyError:
            raise HTTPException(404, "no such rules version") from None
        if format == "md":
            return PlainTextResponse(R.markdown(rec), media_type="text/markdown; charset=utf-8", headers={
                "Content-Disposition": f'attachment; filename="record-of-processing-v{rec["rules_version"]}.md"'})
        return rec

    @app.get("/v1/compliance/ai-act")
    def ai_act(format: Literal["json", "md"] = "json", w: Workspace = Depends(workspace)):
        """EU AI Act evidence (Articles 12, 14, 15, 17 and 26; EN 18286:2026) from this workspace's record and rules.
        A draft for the team and its counsel, not a conformity assessment. ?format=md for Markdown."""
        from customs import ai_act as A
        rec = A.build(spaces, w, golden=golden_cache or None)
        if format == "md":
            return PlainTextResponse(A.markdown(rec), media_type="text/markdown; charset=utf-8", headers={
                "Content-Disposition": 'attachment; filename="ai-act-evidence.md"'})
        return rec

    @app.get("/v1/discovery")
    def discovery(w: Workspace = Depends(workspace)) -> dict:
        """Every agent and tool Customs has seen, from its own record, and which ones the rules don't know."""
        from customs.discovery import inventory
        return inventory(w.gate)

    @app.get("/v1/privacy/requests")
    def privacy_requests(w: Workspace = Depends(workspace)) -> list[dict]:
        """Requests people made about their own data, with their legal deadline and where each one stands."""
        from customs.privacy_ops import Requests
        return Requests(spaces.engine, w.id).list()

    @app.post("/v1/privacy/requests")
    def open_privacy_request(body: PrivacyRequestIn, w: Workspace = Depends(workspace)) -> dict:
        from customs.privacy_ops import Requests
        r = Requests(spaces.engine, w.id).open(body.email, body.kind, "form", body.text or "", body.country)
        w.gate.audit.append(f"privacy:{r['id']}", "privacy_request",
                            {"request": r["id"], "kind": r["kind"], "law": r["law"], "at": r["received_at"]})
        return r

    @app.post("/v1/privacy/retention")
    def retention(days: int | None = None, w: Workspace = Depends(workspace)) -> dict:
        """Clear message text older than the policy's retention period (or ?days=). Runs daily on schedule."""
        from customs.privacy_ops import retention_sweep
        n = days or w.gate.policy.retention_days
        if not n:
            raise HTTPException(400, "no retention period set: add retention_days to the policy, or pass ?days=")
        return retention_sweep(w, n)

    @app.post("/v1/privacy/requests/{rid}/verify")
    def verify_privacy_request(rid: str, w: Workspace = Depends(workspace)) -> dict:
        """The person confirmed the code sent to the address on file: it's really them asking."""
        from customs.privacy_ops import Requests
        reqs = Requests(spaces.engine, w.id)
        r = reqs.get(rid)
        if r is None:
            raise HTTPException(404, "no such request")
        if r["status"] != "awaiting_verification":
            raise HTTPException(400, f"this request is {r['status'].replace('_', ' ')}")
        r["status"] = "verified"
        return reqs.save(r, "they confirmed the code sent to the address on file")

    @app.post("/v1/privacy/requests/{rid}/fulfil")
    def fulfil_privacy_request(rid: str, w: Workspace = Depends(workspace)) -> dict:
        """Carry the request out everywhere, and close it only when the result is proven."""
        from customs.privacy_ops import Requests, erase_everywhere, export
        reqs = Requests(spaces.engine, w.id)
        r = reqs.get(rid)
        if r is None:
            raise HTTPException(404, "no such request")
        if r["status"] == "awaiting_verification":
            raise HTTPException(400, "verify it's them first: they haven't confirmed the code sent to the address on file")
        if r["status"] == "done":
            return r
        email = r["email"]
        if r["kind"] == "access":
            r["result"] = export(w, email)
            what = f"sent them a copy of everything held: {len(r['result']['emails_and_replies'])} emails and replies, " \
                   f"{len(r['result']['uses'])} uses, {len(r['result']['payments'])} payments"
        elif r["kind"] == "opt_out":
            from customs.crm import Contact
            c = w.gate.crm.get_contact(email) or Contact(email=email)
            w.gate.crm.upsert(c.model_copy(update={"opted_out_at": c.opted_out_at or clock.now(), "follow_ups": [], "sequence": None}))
            r["result"] = {"opted_out": True}
            what = "opted out for every agent; follow-ups cancelled"
        elif r["kind"] == "erasure":
            res = erase_everywhere(w, w.store, email, _connectors(w))
            r = reqs.get(rid) or r  # erasure redacted the request's own copy of the address
            r["result"] = {k: v for k, v in res.items() if k != "subject_id"}
            if not res["verified_gone"]:
                r["status"] = "needs_attention"
                return reqs.save(r, f"erased, but the address is still in: {', '.join(res['remaining'])}")
            what = (f"erased everywhere: {res['runs_redacted']} runs redacted, {res['vault_rows_deleted']} private records, "
                    f"{res['deliveries_deleted']} deliveries; a sweep of every store found nothing left")
        else:
            r["result"] = {"note": "correction recorded; the CRM record is updated by a person"}
            what = "correction recorded for a person to apply"
        r["status"] = "done"
        w.gate.audit.append(f"privacy-done:{rid}", "privacy_fulfilled", {"request": rid, "kind": r["kind"], "at": clock.now().isoformat()})
        return reqs.save(r, what)

    # --- audit & evals -------------------------------------------------------------------
    @app.get("/v1/audit")
    def audit(limit: int = 100, w: Workspace = Depends(workspace)) -> list[dict]:
        return w.gate.audit.entries(min(limit, 500))

    @app.get("/v1/audit/export")
    def audit_export_status(w: Workspace = Depends(workspace)) -> dict:
        """Where the record is streamed (set `audit_export:` in the rules), how far delivery has got, and any
        batches set aside after their retries ran out."""
        return spaces.exporter.status(w.id)

    @app.post("/v1/audit/export/secret")
    def audit_export_secret(body: ExportSecretIn | None = None, w: Workspace = Depends(workspace)) -> dict:
        """A new signing secret, shown once (the old one stops working). Optionally save the receiver's token
        (Splunk HEC token, Datadog API key, or a bearer token), which is sent and never shown again."""
        if w.id == DEMO:
            raise HTTPException(403, "open your own workspace to export its record")
        secret = spaces.exporter.rotate_secret(w.id, auth=(body.auth if body and body.auth is not None else None))
        return {"secret": secret, "header": "Customs-Signature: t=<unix seconds>,v1=<hex HMAC-SHA256(secret, '<t>.<body>')>"}

    @app.post("/v1/audit/export/replay")
    def audit_export_replay(from_seq: int = 1, w: Workspace = Depends(workspace)) -> dict:
        """Send again from an entry on: a receiver that was down past the retries, or a new one to backfill."""
        if w.gate.policy.audit_export is None:
            raise HTTPException(400, "no audit_export in the rules")
        spaces.exporter.replay(w.id, from_seq)
        return spaces.exporter.status(w.id)

    @app.post("/v1/audit/export/test")
    def audit_export_test(w: Workspace = Depends(workspace)) -> dict:
        """Send what's due now and report how it went."""
        if w.gate.policy.audit_export is None:
            raise HTTPException(400, "no audit_export in the rules")
        spaces.exporter.deliver(w.id)
        return spaces.exporter.status(w.id)

    @app.get("/v1/audit/verify")
    def verify(w: Workspace = Depends(workspace)) -> dict:
        ok, bad = w.gate.audit.verify()
        return {"ok": ok, "first_bad_seq": bad, "entries": w.gate.audit.count()}

    real_cache: dict = {}
    real_lock = threading.Lock()
    snapshot = Path(__file__).resolve().parent.parent / "evals" / "real" / "results.json"

    def score_real() -> None:
        from customs.judge import batch_judge
        from customs.real_evals import evaluate
        if not real_lock.acquire(blocking=False):
            return  # already scoring
        try:
            judge = batch_judge(spaces.engine)
            if judge is None and snapshot.exists():
                real_cache.clear()  # no model here: keep the last measurement that had one
                real_cache.update({**json.loads(snapshot.read_text()), "from_snapshot": True})
                return
            from customs.real_evals import SETS
            sets = {name: {"match_only": evaluate(None, days=d),
                           "with_judge": evaluate(judge, workers=2, days=d) if judge else None}
                    for name, d in SETS.items()}
            out = {"measured_at": datetime.now(timezone.utc).isoformat(), "sets": sets,
                   "match_only": sets["heldout"]["match_only"], "with_judge": sets["heldout"]["with_judge"],
                   "judge_model": (getattr(judge, "last", {}).get("provider")
                                   or f"groq:{os.getenv('GROQ_JUDGE_MODEL', 'openai/gpt-oss-120b')}") if judge else None}
            real_cache.clear()
            real_cache.update(out)
        finally:
            real_lock.release()

    _cache: dict = {}
    app.state.read_cache = _cache  # cleared when the sample is reloaded

    @app.get("/v1/process-map")
    def process_map(w: Workspace = Depends(workspace)) -> dict:
        """Every path this workspace's agents took, counted across runs, from the audit record."""
        from customs.process_map import build
        if w.kind == "sample":  # read-only: build it once per load, not once per visitor
            key = ("map", w.id)
            if key not in _cache:
                _cache[key] = build(w.gate.audit.entries(limit=5000))
            return _cache[key]
        return build(w.gate.audit.entries(limit=5000))

    @app.get("/v1/evals/real")
    def evals_real(fresh: bool = False, w: Workspace = Depends(workspace)) -> dict:
        """Hand-labeled claims from real model drafts, scored with and without the claim judge.

        Scoring with the judge takes about a minute on a free model tier, so this returns the latest
        scores at once and refreshes them in the background at most hourly. fresh=true waits for a new score.
        """
        if fresh and w.is_owner:  # a fresh score costs a minute of model calls, so only the owner can ask for one
            score_real()
        elif not real_cache or (datetime.now(timezone.utc) - datetime.fromisoformat(real_cache["measured_at"])).total_seconds() > 3600:
            threading.Thread(target=score_real, daemon=True).start()
        if real_cache:
            return {**real_cache, "scoring": real_lock.locked()}
        if snapshot.exists():
            return {**json.loads(snapshot.read_text()), "scoring": True, "from_snapshot": True}
        return {"scoring": True}

    golden_cache: dict = {}
    golden_lock = threading.Lock()

    def score_golden() -> dict:
        # The result depends only on this build's code and cases, so score once per process.
        with golden_lock:
            if not golden_cache:
                from customs.evals import evaluate, load_cases
                report = evaluate(load_cases())
                golden_cache.update({k: v for k, v in report.items() if k not in ("misses", "rows")} | {
                    "misses": report["misses"][:20], "scored_at": datetime.now(timezone.utc).isoformat()})
        return golden_cache

    def warm_golden() -> None:
        def quiet():
            try:
                score_golden()
            except Exception:  # the app shut down mid-score (tests do); the next request scores again
                logging.getLogger('customs').warning('the app shut down mid-score (tests do); the next request sco', exc_info=True)
        threading.Thread(target=quiet, daemon=True).start()

    on_start.append(warm_golden)

    @app.get("/v1/evals/golden")
    def golden() -> dict:
        """The built cases, scored once per deploy (the result can't change until the code does)."""
        return score_golden()

    return app


app = create_app()
