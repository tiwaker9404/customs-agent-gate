"""Team changes apply at once on every instance, and every role change and removal is in the record."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from customs import auth, db
from customs.api import create_app
from customs.privacy import subject_id
from customs.workspaces import Workspaces


@pytest.fixture
def two_instances(monkeypatch):
    monkeypatch.delenv("CUSTOMS_OWNER_WORKSPACE", raising=False)
    eng = db.make_engine("sqlite://")
    with TestClient(create_app(Workspaces(eng))) as one, TestClient(create_app(Workspaces(eng))) as two:
        yield one, two


def _as(client, email):
    client.cookies.set(auth.COOKIE, auth.session_token(email))
    return client


def _team_changes(client, ws):
    return [e["record"] for e in client.get(f"/v1/audit?ws={ws}&limit=200").json()
            if e.get("decision") == "team_change"]


def test_a_removal_made_elsewhere_applies_at_once(two_instances):
    one, two = two_instances
    ws = one.post("/v1/workspaces", json={"name": "Team"}).json()["workspace"]
    _as(one, "ana@acme.example").post(f"/v1/members?ws={ws}", json={"email": "ana@acme.example", "role": "owner"})
    one.post(f"/v1/members?ws={ws}", json={"email": "bo@acme.example", "role": "viewer"})
    assert _as(two, "bo@acme.example").get(f"/v1/audit?ws={ws}").status_code == 200  # bo is in
    from sqlalchemy import delete
    eng = two.app.state.spaces.engine
    with eng.begin() as c:  # another machine takes bo off the team: nothing in this process is told
        c.execute(delete(db.members).where(db.members.c.tenant == ws, db.members.c.email == "bo@acme.example"))
    assert two.get(f"/v1/audit?ws={ws}").status_code == 401  # refused on the very next request


def test_role_changes_and_removals_are_recorded_without_addresses(two_instances):
    one, _ = two_instances
    ws = one.post("/v1/workspaces", json={"name": "Team"}).json()["workspace"]
    _as(one, "ana@acme.example").post(f"/v1/members?ws={ws}", json={"email": "ana@acme.example", "role": "owner"})
    one.post(f"/v1/members?ws={ws}", json={"email": "bo@acme.example", "role": "viewer"})
    one.post(f"/v1/members?ws={ws}", json={"email": "bo@acme.example", "role": "viewer"})    # no change: no entry
    one.post(f"/v1/members?ws={ws}", json={"email": "bo@acme.example", "role": "approver"})
    one.delete(f"/v1/members/bo@acme.example?ws={ws}")
    bo = subject_id("bo@acme.example")
    mine = [(r.get("role"), r.get("was")) for r in _team_changes(one, ws) if r.get("member") == bo]
    assert sorted(mine, key=str) == sorted([("viewer", None), ("approver", "viewer"), (None, "approver")], key=str)
    raw = one.get(f"/v1/audit?ws={ws}&limit=200").text
    assert "bo@acme.example" not in raw and "ana@acme.example" not in raw  # fingerprints only


def test_the_last_owner_cannot_be_removed_or_demoted(two_instances):
    one, _ = two_instances
    ws = one.post("/v1/workspaces", json={"name": "Team"}).json()["workspace"]
    _as(one, "ana@acme.example").post(f"/v1/members?ws={ws}", json={"email": "ana@acme.example", "role": "owner"})
    assert one.delete(f"/v1/members/ana@acme.example?ws={ws}").status_code == 409
    assert one.post(f"/v1/members?ws={ws}", json={"email": "ana@acme.example", "role": "viewer"}).status_code == 409
    assert one.delete(f"/v1/members/nobody@acme.example?ws={ws}").status_code == 404
