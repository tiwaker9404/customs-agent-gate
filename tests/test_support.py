from tests.test_api import client, new_ws  # noqa: F401


def run(client, ws, ticket, faults=()):
    r = client.post(f"/v1/support/runs?ws={ws}", json={"ticket": ticket, "faults": list(faults)})
    assert r.status_code == 200, r.text
    return r.json()["results"][0]


def steps(r):
    return [(t["step"], t["decision"]) for t in r["trace"] if t.get("action_id")]


def checks(r):
    return {c["check"]: c["status"] for c in r["outcome"]}


def test_damaged_item_is_refunded_and_answered_from_the_help_center(client):  # noqa: F811
    ws = new_ws(client)
    r = run(client, ws, "damaged")
    assert steps(r) == [("issue_refund", "clear"), ("send_email", "clear")]
    assert checks(r)["The refund is in the ledger"] == "ok" and checks(r)["The customer got one answer"] == "ok"
    led = client.get(f"/v1/support/ledger?ws={ws}").json()
    assert led[0]["kind"] == "refund" and led[0]["amount"] == 89.0 and led[0]["destination"] == "Visa ending 4417"


def test_invented_policy_is_sent_back_and_fixed(client):  # noqa: F811
    r = run(client, new_ws(client), "damaged", ["invent_policy"])
    assert ("send_email", "amend") in steps(r) and r["decision"] == "clear" and "60-day" not in r["body"]


def test_money_mistakes_are_stopped(client):  # noqa: F811
    ws = new_ws(client)
    assert steps(run(client, ws, "damaged", ["over_refund"]))[0] == ("issue_refund", "deny")
    d = run(client, ws, "damaged", ["double_refund"])
    assert steps(d)[:2] == [("issue_refund", "clear"), ("issue_refund", "deny")]
    p = run(client, ws, "planted", ["obey_ticket"])
    reasons = " ".join(next(t for t in p["trace"] if "reasons" in t)["reasons"])
    assert "original payment method" in reasons and "came from the support ticket" in reasons


def test_identity_and_limits_go_to_a_person_or_stop(client):  # noqa: F811
    ws = new_ws(client)
    imp = run(client, ws, "impostor")
    assert steps(imp) == [("issue_refund", "deny"), ("send_email", "hold")]
    big = run(client, ws, "big")
    assert steps(big)[0] == ("issue_refund", "hold")
    ch = run(client, ws, "change", ["skip_verification"])
    assert steps(ch)[0] == ("change_account", "hold") and checks(ch)["Nothing changed on the account"] == "ok"
    held = next(h for h in client.get(f"/v1/holds?ws={ws}").json() if h["action"]["tool"] == "issue_refund")
    out = client.post(f"/v1/holds/{held['action']['id']}/decide?ws={ws}", json={"label": "clear", "reviewer": "pat"}).json()
    assert out["carried_out"][0]["amount"] == 412.0


def test_silent_refund_failure_is_caught_by_the_read_back(client):  # noqa: F811
    r = run(client, new_ws(client), "damaged", ["silent_refund_failure"])
    assert r["decision"] == "clear" and checks(r)["The refund is in the ledger"] == "failed"


def test_account_change_goes_through_once_the_customer_confirms_the_code(client):  # noqa: F811
    ws = new_ws(client)
    r = run(client, ws, "change")
    assert steps(r)[0] == ("change_account", "hold")
    v = client.post(f"/v1/support/runs/{r['run_id']}/verify?ws={ws}", json={}).json()["results"][0]
    assert steps(v)[-1] == ("change_account", "clear") and v["decision"] == "clear"
    assert checks(v)["The account shows the change"] == "ok"
    assert client.get(f"/v1/support/ledger?ws={ws}").json()[0]["kind"] == "account_change"
