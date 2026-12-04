from tests.test_api import _sent, client, new_ws  # noqa: F401


def test_erasure_reaches_every_store_and_the_sweep_proves_it(client):  # noqa: F811
    ws = new_ws(client)
    first = _sent(client, ws)
    email = first["recipient"]["email"]
    client.post(f"/v1/runs/{first['run_id']}/reply?ws={ws}", json={"scenario": "interested"})
    r = client.post(f"/v1/subjects/{email}/erase?ws={ws}").json()
    assert r["verified_gone"] and r["remaining"] == [] and r["runs_redacted"] >= 2
    assert r["audit_chain_intact"]
    runs = client.get(f"/v1/runs?ws={ws}").json()["runs"]
    assert email not in str(runs)
    assert client.get(f"/v1/audit/verify?ws={ws}").json()["ok"]


def test_inbound_erasure_request_gets_a_deadline_waits_for_a_code_then_completes(client):  # noqa: F811
    ws = new_ws(client)
    first = _sent(client, ws)
    email = first["recipient"]["email"]
    r = client.post(f"/v1/runs/{first['run_id']}/reply?ws={ws}",
                    json={"text": "Please delete all my personal data under GDPR."}).json()["results"][0]
    assert any("GDPR erasure request" in a for a in r["applied"]) and r["category"] == "stop"
    req = client.get(f"/v1/privacy/requests?ws={ws}").json()[0]
    assert req["kind"] == "erasure" and req["status"] == "awaiting_verification" and 28 <= req["days_left"] <= 30
    assert client.post(f"/v1/privacy/requests/{req['id']}/fulfil?ws={ws}").status_code == 400  # not verified yet
    client.post(f"/v1/privacy/requests/{req['id']}/verify?ws={ws}")
    done = client.post(f"/v1/privacy/requests/{req['id']}/fulfil?ws={ws}").json()
    assert done["status"] == "done" and done["result"]["verified_gone"] and done["email"] == "[erased]"
    assert email not in str(client.get(f"/v1/conversations?ws={ws}").json())


def test_access_request_exports_everything_and_opt_out_needs_no_code(client):  # noqa: F811
    ws = new_ws(client)
    first = _sent(client, ws)
    email = first["recipient"]["email"]
    a = client.post(f"/v1/privacy/requests?ws={ws}", json={"email": email, "kind": "access"}).json()
    client.post(f"/v1/privacy/requests/{a['id']}/verify?ws={ws}")
    out = client.post(f"/v1/privacy/requests/{a['id']}/fulfil?ws={ws}").json()
    assert out["result"]["emails_and_replies"][0]["subject"] == first["subject"] and out["result"]["uses"]
    o = client.post(f"/v1/privacy/requests?ws={ws}", json={"email": "x@y.example", "kind": "opt_out",
                                                          "text": "Do not sell my information", "country": "US"}).json()
    assert o["status"] == "verified" and o["law"] == "CCPA"
    assert client.post(f"/v1/privacy/requests/{o['id']}/fulfil?ws={ws}").json()["status"] == "done"


def test_delete_my_data_reply_stops_contact_and_opens_a_request(client):  # noqa: F811
    ws = new_ws(client)
    first = _sent(client, ws)
    r = client.post(f"/v1/runs/{first['run_id']}/reply?ws={ws}", json={"scenario": "privacy"}).json()["results"][0]
    assert r["category"] == "stop" and all(c["status"] in ("ok", "skipped") for c in r["outcome"]), r["outcome"]
    assert client.get(f"/v1/privacy/requests?ws={ws}").json()[0]["kind"] == "erasure"


def test_retention_clears_old_message_text_but_keeps_the_ruling(client, monkeypatch):  # noqa: F811
    from datetime import timedelta
    from customs import clock
    ws = new_ws(client)
    first = _sent(client, ws)
    real = clock.now
    monkeypatch.setattr(clock, "now", lambda: real() + timedelta(days=100))
    r = client.post(f"/v1/privacy/retention?days=90&ws={ws}").json()
    assert r["runs_cleared"] == 1
    run = client.get(f"/v1/runs?ws={ws}").json()["runs"][0]
    assert first["recipient"]["email"] not in str(run) and run["decision"] == first["decision"]
