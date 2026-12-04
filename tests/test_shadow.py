"""Shadow mode: Customs watches without stopping, and reports what it would have stopped."""
from tests.test_api import client, new_ws  # noqa: F401


def test_watched_agents_go_through_and_the_report_says_what_would_have_been_stopped(client):  # noqa: F811
    ws = new_ws(client)
    assert client.post(f"/v1/shadow?ws={ws}", json={"agents": ["support-agent"]}).json()["shadow_agents"] == ["support-agent"]
    r = client.post(f"/v1/support/runs?ws={ws}", json={"ticket": "damaged", "faults": ["over_refund"]}).json()["results"][0]
    refund = next(t for t in r["trace"] if t["step"] == "issue_refund")
    assert refund["decision"] == "clear"  # it went through
    rep = client.get(f"/v1/shadow?ws={ws}").json()
    assert rep["watched"] >= 1 and rep["would_have"]["deny"] >= 1 and rep["by_agent"]["support-agent"] >= 1
    assert rep["money_it_would_have_held"] > 0 and rep["examples"][0]["would_have"] == "deny"
    assert "shadow" in client.get(f"/v1/policy?ws={ws}").text


def test_other_agents_and_enforce_again_are_unaffected(client):  # noqa: F811
    ws = new_ws(client)
    client.post(f"/v1/shadow?ws={ws}", json={"agents": ["support-agent"]})
    p = client.post(f"/v1/payables/runs?ws={ws}", json={"item": "price", "faults": []}).json()["results"][0]
    assert any(t.get("decision") in ("hold", "deny") for t in p["trace"])  # payables still enforced
    client.post(f"/v1/shadow?ws={ws}", json={"agents": ["support-agent"], "on": False})
    r = client.post(f"/v1/support/runs?ws={ws}", json={"ticket": "damaged", "faults": ["over_refund"]}).json()["results"][0]
    assert next(t for t in r["trace"] if t["step"] == "issue_refund")["decision"] == "deny"


def test_raw_inspect_in_shadow_returns_clear_with_the_real_ruling(client):  # noqa: F811
    ws = new_ws(client)
    client.post(f"/v1/shadow?ws={ws}", json={"agents": ["*"]})
    client.post(f"/v1/contacts?ws={ws}", json={"email": "x@acme.example", "opted_out": True})
    v = client.post(f"/v1/inspect?ws={ws}", json={"tool": "send_email", "agent_id": "gtm-agent",
                    "recipient": {"email": "x@acme.example", "company_domain": "acme.example"},
                    "subject": "hi", "body": "Worth a call?"}).json()
    assert v["decision"] == "clear" and v["shadow"] in ("deny", "hold")
