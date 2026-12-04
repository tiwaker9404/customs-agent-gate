"""Team workspaces: Google sign-in, roles, and approvals with a verified identity."""
from customs import auth
from tests.test_api import client, new_ws  # noqa: F401


def as_user(client, email):
    client.cookies.set(auth.COOKIE, auth.session_token(email, email.split("@")[0]))


def test_claiming_a_workspace_limits_it_to_its_team_by_role(client):  # noqa: F811
    ws = new_ws(client)
    assert client.post(f"/v1/members?ws={ws}", json={"email": "x@co.example"}).status_code == 401  # must sign in
    as_user(client, "ana@co.example")
    team = client.post(f"/v1/members?ws={ws}", json={"email": "ben@co.example", "role": "viewer"}).json()
    assert {"email": "ana@co.example", "role": "owner"} in team and {"email": "ben@co.example", "role": "viewer"} in team

    client.cookies.clear()
    assert client.get(f"/v1/holds?ws={ws}").status_code == 401  # strangers are out
    as_user(client, "ben@co.example")
    assert client.get(f"/v1/holds?ws={ws}").status_code == 200  # a viewer can read
    r = client.post(f"/v1/support/runs?ws={ws}", json={"ticket": "damaged"})
    assert r.status_code == 403 and "viewer" in r.json()["detail"]  # but not act
    assert client.get(f"/v1/me?ws={ws}").json()["role"] == "viewer"

    # data subjects and webhooks still reach it
    client.cookies.clear()
    assert client.post(f"/v1/privacy/requests?ws={ws}", json={"email": "jo.alvarez@gmail.com", "kind": "access"}).status_code != 401


def test_two_person_approval_needs_two_signed_in_approvers(client):  # noqa: F811
    ws = new_ws(client)
    as_user(client, "ana@co.example")
    client.post(f"/v1/members?ws={ws}", json={"email": "cy@co.example", "role": "approver"})
    r = client.post(f"/v1/payables/runs?ws={ws}", json={"item": "big"}).json()["results"][0]
    hid = next(t["action_id"] for t in r["trace"] if t.get("decision") == "hold")
    first = client.post(f"/v1/holds/{hid}/decide?ws={ws}", json={"label": "clear", "reviewer": "someone else"}).json()
    assert first["approvals"][0] == {**first["approvals"][0], "reviewer": "ana@co.example", "verified": True}
    again = client.post(f"/v1/holds/{hid}/decide?ws={ws}", json={"label": "clear", "reviewer": "a second name"})
    assert again.status_code == 409  # typing another name doesn't make a second person
    as_user(client, "cy@co.example")
    done = client.post(f"/v1/holds/{hid}/decide?ws={ws}", json={"label": "clear"}).json()
    assert done.get("label") == "clear" and not done.get("waiting_for")
    as_user(client, "dee@co.example")  # not a member
    assert client.get(f"/v1/holds?ws={ws}").status_code == 401
