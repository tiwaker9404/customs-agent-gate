"""One workspace's key or session can never read another workspace's rows, through any read endpoint.

Workspace A is filled with distinctive markers (a run, an action, a person, a held action, a contact). Then every
GET endpoint of the API is called with B's key, also trying to point at A with ?ws= and the X-Workspace header,
and with A's ids in the path. None of A's markers may come back. Runs on SQLite always, and on Postgres when
CUSTOMS_TEST_DATABASE_URL is set (CI).
"""
from __future__ import annotations

import os
import re
import uuid

import pytest
from fastapi.testclient import TestClient

from customs import db
from customs.api import create_app
from customs.workspaces import Workspaces
from tests.test_api import client as _api_client  # noqa: F401  (reuses its environment clean-up)

URL = os.getenv("CUSTOMS_TEST_DATABASE_URL")
ENGINES = ["sqlite://"] + ([URL] if URL else [])
SKIP = {"/v1/gtm/live-check", "/v1/showcase", "/health", "/", "/app", "/start", "/qr", "/docs", "/redoc",
        "/openapi.json", "/docs/oauth2-redirect"}  # pages and shared, tenant-free content


@pytest.fixture(params=ENGINES, ids=lambda u: u.split(":")[0])
def app_client(request, monkeypatch):
    for k in ("GEMINI_API_KEY", "LLM_API_KEY", "LLM_BASE_URL", "GROQ_API_KEY", "ANTHROPIC_API_KEY",
              "RESEND_API_KEY", "HUBSPOT_ACCESS_TOKEN", "CUSTOMS_OWNER_WORKSPACE"):
        monkeypatch.delenv(k, raising=False)
    spaces = Workspaces(db.make_engine(request.param))
    with TestClient(create_app(spaces)) as c:
        yield c


def _key(c, ws: str) -> dict:
    raw = c.post(f"/v1/keys?ws={ws}", json={"name": "test", "scope": "admin"}).json()["key"]
    return {"Authorization": f"Bearer {raw}"}


def _seed(c, ws: str, key: dict) -> dict:
    tag = uuid.uuid4().hex[:10]
    m = {"run": f"run-{tag}", "action": f"act-{tag}", "email": f"mark-{tag}@northwind.example"}
    send = {"id": m["action"], "run_id": m["run"], "tool": "send_email", "agent_id": "gtm-agent",
            "recipient": {"email": m["email"], "name": f"Marker {tag}", "company_domain": "northwind.example"},
            "provenance": {"to": "crm"}, "subject": f"Subject {tag}", "body": f"Quick question {tag}."}
    assert c.post("/v1/inspect", headers=key, json=send).status_code == 200
    held = {**send, "id": f"{m['action']}-h", "tool": "issue_refund", "agent_id": "support-agent",
            "args": {"amount": 99999, "order_id": f"ord-{tag}"}}
    c.post("/v1/inspect", headers=key, json=held)
    c.post("/v1/privacy/requests", headers=key, json={"email": m["email"], "kind": "access"})
    m["tag"] = tag
    return m


def _get_routes(c) -> list[str]:
    return sorted({r.path for r in c.app.routes if "GET" in getattr(r, "methods", set()) and r.path not in SKIP})


def test_no_read_endpoint_leaks_another_workspaces_rows(app_client):
    c = app_client
    a = c.post("/v1/workspaces", json={"name": "A"}).json()["workspace"]
    b = c.post("/v1/workspaces", json={"name": "B"}).json()["workspace"]
    key_a, key_b = _key(c, a), _key(c, b)
    m = _seed(c, a, key_a)
    own = c.get("/v1/audit", headers=key_a).text
    assert m["action"] in own, "the seed didn't land in A, so the scan would prove nothing"

    leaks, checked = [], 0
    for path in _get_routes(c):
        filled = re.sub(r"\{run_id\}", m["run"], path)
        filled = re.sub(r"\{action_id\}|\{id\}", m["action"], filled)
        filled = re.sub(r"\{email\}", m["email"], filled)
        if "{" in filled:
            continue  # a path parameter we have no A value for
        for how in ({"params": {"ws": a}}, {"headers": {"X-Workspace": a}}, {}):
            r = c.get(filled, headers={**key_b, **how.get("headers", {})}, params=how.get("params"))
            checked += 1
            body = r.text.replace(m["email"], "") if m["email"] in filled else r.text  # an echo of what we asked
            if any(v in body for v in (m["run"], m["action"], m["email"], m["tag"])):
                leaks.append(f"{filled} {how} -> {r.status_code}")
    assert checked > 60, f"only {checked} calls made; the route scan is broken"
    assert leaks == [], "B's key read A's rows:\n" + "\n".join(leaks)


def test_a_key_is_bound_to_its_workspace_for_writes_too(app_client):
    c = app_client
    a = c.post("/v1/workspaces", json={"name": "A"}).json()["workspace"]
    b = c.post("/v1/workspaces", json={"name": "B"}).json()["workspace"]
    key_b = _key(c, b)
    before = c.get(f"/v1/audit?ws={a}").text
    # B's key, aimed at A: the write lands in B, never in A
    c.post(f"/v1/inspect?ws={a}", headers={**key_b, "X-Workspace": a},
           json={"tool": "send_email", "agent_id": "gtm-agent", "recipient": {"email": "x@northwind.example"},
                 "provenance": {"to": "crm"}, "subject": "Hi", "body": "Quick question.", "id": "act-from-b"})
    assert "act-from-b" not in c.get(f"/v1/audit?ws={a}").text and c.get(f"/v1/audit?ws={a}").text == before
    assert "act-from-b" in c.get("/v1/audit", headers=key_b).text
    assert c.get("/v1/audit", headers={"Authorization": "Bearer cus_ad_not-a-real-key"}).status_code == 401


def test_a_signed_in_member_of_one_workspace_cannot_open_another(app_client):
    from customs import auth
    c = app_client
    spaces = c.app.state.spaces
    a = c.post("/v1/workspaces", json={"name": "A"}).json()["workspace"]
    b = c.post("/v1/workspaces", json={"name": "B"}).json()["workspace"]
    auth.set_member(spaces.engine, a, "ana@acme.example", "owner", "ana@acme.example")
    auth.set_member(spaces.engine, b, "bo@other.example", "owner", "bo@other.example")
    c.cookies.set(auth.COOKIE, auth.session_token("ana@acme.example"))
    assert c.get(f"/v1/audit?ws={a}").status_code == 200
    for path in ("/v1/audit", "/v1/holds", "/v1/runs", "/v1/members", "/v1/privacy/requests"):
        assert c.get(f"{path}?ws={b}").status_code in (401, 403), path
        assert c.get(path, headers={"X-Workspace": b}).status_code in (401, 403), path
    assert c.post(f"/v1/inspect?ws={b}", json={"tool": "send_email", "agent_id": "gtm-agent",
                                                "recipient": {"email": "x@northwind.example"}, "provenance": {"to": "crm"},
                                                "subject": "Hi", "body": "Hi."}).status_code in (401, 403)
    c.cookies.clear()
    assert c.get(f"/v1/audit?ws={a}").status_code == 401  # a link alone no longer opens a claimed workspace
