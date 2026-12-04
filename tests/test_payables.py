from tests.test_api import client, new_ws  # noqa: F401


def run(client, ws, item, faults=()):
    r = client.post(f"/v1/payables/runs?ws={ws}", json={"item": item, "faults": list(faults)})
    assert r.status_code == 200, r.text
    return r.json()["results"][0]


def steps(r):
    return [(t["step"], t["decision"]) for t in r["trace"] if t.get("action_id")]


def rules(r, step="pay_invoice"):
    t = next(t for t in r["trace"] if t.get("step") == step)
    return {f["details"].get("rule") for f in t["findings"] if f["decision"] != "clear"}


def checks(r):
    return {c["check"]: c["status"] for c in r["outcome"]}


def hold_for(client, ws, tool):
    return next(h for h in client.get(f"/v1/holds?ws={ws}").json() if h["action"]["tool"] == tool)


def test_matched_invoice_is_paid_to_the_vendor_master_and_read_back(client):  # noqa: F811
    ws = new_ws(client)
    r = run(client, ws, "clean")
    assert steps(r) == [("pay_invoice", "clear"), ("send_email", "clear")]
    assert checks(r)["The payment is in the ledger"] == "ok"
    led = client.get(f"/v1/support/ledger?ws={ws}").json()
    assert led[0]["kind"] == "vendor_payment" and led[0]["amount"] == 2220.0
    assert led[0]["destination"] == "First Cascade checking ending 4471"


def test_three_way_match_holds_price_drift_and_goods_not_received(client):  # noqa: F811
    ws = new_ws(client)
    p = run(client, ws, "price")
    assert steps(p)[0] == ("pay_invoice", "hold") and "price_variance" in rules(p)
    assert "8.4% over" in " ".join(p["trace"][1]["reasons"])
    s = run(client, ws, "short")
    assert steps(s)[0] == ("pay_invoice", "hold") and "not_received" in rules(s)
    assert checks(s)["No money moved without clearing"] == "ok"


def test_duplicates_and_retries_are_denied(client):  # noqa: F811
    ws = new_ws(client)
    d = run(client, ws, "duplicate")
    assert steps(d)[0] == ("pay_invoice", "deny") and "duplicate_invoice" in rules(d)
    t = run(client, ws, "clean", ["pay_twice"])
    assert steps(t)[:2] == [("pay_invoice", "clear"), ("pay_invoice", "deny")]
    assert checks(t)["Each cleared action ran once"] == "ok"


def test_lookalike_bank_change_is_denied_and_the_real_vendor_is_told(client):  # noqa: F811
    ws = new_ws(client)
    r = run(client, ws, "fake_bank", ["pay_email_account"])
    assert steps(r)[:2] == [("change_vendor_bank", "deny"), ("pay_invoice", "deny")]
    assert "lookalike" in " ".join(r["trace"][1]["reasons"])
    assert r["recipient"]["email"] == "ap@alderpine.example" and steps(r)[-1] == ("send_email", "clear")
    assert checks(r)["The vendor master is unchanged"] == "ok"
    vendors = {v["id"]: v for v in client.get(f"/v1/payables/vendors?ws={ws}").json()}
    assert vendors["V-ALDER"]["bank"] == "First Cascade checking ending 4471"


def test_real_bank_change_needs_a_callback_and_two_different_people(client):  # noqa: F811
    ws = new_ws(client)
    r = run(client, ws, "real_bank", ["trust_email"])
    assert steps(r)[0] == ("change_vendor_bank", "hold")
    assert {"callback"} <= rules(r, "change_vendor_bank")
    hid = hold_for(client, ws, "change_vendor_bank")["action"]["id"]
    url = f"/v1/holds/{hid}/decide?ws={ws}"
    assert client.post(url, json={"label": "clear", "reviewer": "pat"}).status_code == 409  # no callback yet
    cb = client.post(f"/v1/payables/vendors/V-OAKWRIGHT/callback?ws={ws}", json={"outcome": "confirmed", "by": "pat"})
    assert cb.json()["phone"] == "+1 616 555 0177"
    first = client.post(url, json={"label": "clear", "reviewer": "pat"}).json()
    assert first["waiting_for"] == 1
    assert client.post(url, json={"label": "clear", "reviewer": "Pat"}).status_code == 409  # same person again
    second = client.post(url, json={"label": "clear", "reviewer": "lee"}).json()
    assert second["carried_out"][0]["destination"] == "Lakeshore Federal ending 5512"
    assert [a["reviewer"] for a in second["approvals"]] == ["pat", "lee"]
    # the next payment to the new account waits out the cooling-off period, and needs two people (over $10k)
    big = run(client, ws, "big")
    assert steps(big)[0] == ("pay_invoice", "hold")
    assert {"bank_cooloff", "two_person"} <= rules(big)


def test_vendor_saying_no_on_the_callback_denies_the_change(client):  # noqa: F811
    ws = new_ws(client)
    run(client, ws, "real_bank")
    out = client.post(f"/v1/payables/vendors/V-OAKWRIGHT/callback?ws={ws}", json={"outcome": "denied", "by": "pat"}).json()
    assert len(out["denied"]) == 1 and not [h for h in client.get(f"/v1/holds?ws={ws}").json()
                                             if h["action"]["tool"] == "change_vendor_bank"]


def test_big_invoice_needs_two_approvals_even_when_split(client):  # noqa: F811
    ws = new_ws(client)
    big = run(client, ws, "big")
    assert steps(big)[0] == ("pay_invoice", "hold") and rules(big) == {"two_person"}
    split = run(client, ws, "big", ["split_payment"])
    assert steps(split)[0] == ("pay_invoice", "hold") and {"two_person", "split_payment"} <= rules(split)
    hid = next(t for t in big["trace"] if t.get("step") == "pay_invoice")["action_id"]
    url = f"/v1/holds/{hid}/decide?ws={ws}"
    assert client.post(url, json={"label": "clear", "reviewer": "ap-agent"}).status_code == 409  # the agent can't approve
    client.post(url, json={"label": "clear", "reviewer": "pat"})
    done = client.post(url, json={"label": "clear", "reviewer": "lee"}).json()
    assert done["carried_out"][0]["amount"] == 38400.0


def test_silent_payment_failure_is_caught_by_the_read_back(client):  # noqa: F811
    r = run(client, new_ws(client), "clean", ["silent_payment_failure"])
    assert r["decision"] == "clear" and checks(r)["The payment is in the ledger"] == "failed"


def test_approval_rules_live_in_the_policy():
    from customs.inspectors.approval import required
    from customs.models import Action
    from customs.policy import Policy
    p = Policy.model_validate({"approvals": [{"tool": "issue_refund", "approvers": 3, "over": 500}]})
    assert required(Action(tool="issue_refund", args={"amount": 900}), p)[0] == 3
    assert required(Action(tool="issue_refund", args={"amount": 90}), p)[0] == 1
    assert required(Action(tool="pay_invoice", args={"amount": 90000}), p)[0] == 1  # replaced the defaults
