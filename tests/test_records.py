from tests.test_api import client, new_ws  # noqa: F401


def run(client, ws, job, faults=()):
    r = client.post(f"/v1/records/runs?ws={ws}", json={"job": job, "faults": list(faults)})
    assert r.status_code == 200, r.text
    return r.json()["results"][0]


def steps(r):
    return [(t["step"], t["decision"]) for t in r["trace"] if t.get("action_id")]


def rules(r, i=0):
    t = [t for t in r["trace"] if t.get("action_id")][i]
    return {f["details"].get("rule") for f in t["findings"] if f["decision"] != "clear"}


def checks(r):
    return {c["check"]: c["status"] for c in r["outcome"]}


def row(client, ws, sku):
    return next(x for x in client.get(f"/v1/records/inventory?ws={ws}").json() if x["sku"] == sku)


def test_receipt_is_booked_and_read_back(client):  # noqa: F811
    ws = new_ws(client)
    r = run(client, ws, "linen")
    assert steps(r) == [("write_record", "clear")] and checks(r)["The table shows the write"] == "ok"
    assert row(client, ws, "THR-LIN-NAT")["on_hand"] == 85 + 160


def test_contract_sends_back_types_and_codes_and_stops_ghost_rows_and_jumps(client):  # noqa: F811
    ws = new_ws(client)
    t = run(client, ws, "linen", ["units_as_text", "bad_location"])
    assert steps(t) == [("write_record", "amend"), ("write_record", "clear")] and {"type", "enum"} <= rules(t)
    g = run(client, ws, "lamps", ["typo_sku"])
    assert steps(g)[0] == ("write_record", "deny") and "unknown_key" in rules(g)
    j = run(client, ws, "tables", ["tenfold"])
    assert steps(j)[0] == ("write_record", "hold") and "max_change" in rules(j)
    assert row(client, ws, "TBL-OAK-SIDE")["on_hand"] == 12


def test_partial_write_is_rolled_back_by_the_read_back(client):  # noqa: F811
    ws = new_ws(client)
    r = run(client, ws, "lamps", ["partial_write"])
    assert checks(r)["The table shows the write"] == "failed" and checks(r)["Rolled back automatically"] == "ok"
    assert row(client, ws, "LMP-FLR-WAL")["on_hand"] == 30 and "last_received" not in row(client, ws, "LMP-FLR-WAL")


def test_rollback_goes_through_customs_and_never_clobbers_a_later_write(client):  # noqa: F811
    ws = new_ws(client)
    first = run(client, ws, "linen")
    aid = first["trace"][1]["action_id"]
    run(client, ws, "linen")  # a later write to the same row
    held = client.post(f"/v1/actions/{aid}/rollback?ws={ws}", json={"reason": "wrong count"}).json()
    assert held["decision"] == "hold" and "changed again" in held["reasons"][0]
    assert row(client, ws, "THR-LIN-NAT")["on_hand"] == 85 + 320
    last = client.get(f"/v1/runs?ws={ws}&limit=1").json()["runs"][0]["trace"][1]["action_id"]
    ok = client.post(f"/v1/actions/{last}/rollback?ws={ws}", json={}).json()
    assert ok["decision"] == "clear" and ok["restored"] is True
    assert row(client, ws, "THR-LIN-NAT")["on_hand"] == 85 + 160
    first_only = client.post(f"/v1/records/runs?ws={new_ws(client)}", json={"job": "linen"}).json()["results"][0]
    assert first_only["decision"] == "clear"
    again = client.post(f"/v1/actions/{last}/rollback?ws={ws}", json={}).json()
    assert again["decision"] == "deny"


def test_bank_change_can_be_rolled_back_and_money_cannot(client):  # noqa: F811
    ws = new_ws(client)
    r = client.post(f"/v1/payables/runs?ws={ws}", json={"item": "real_bank"}).json()["results"][0]
    hid = r["trace"][1]["action_id"]
    client.post(f"/v1/payables/vendors/V-OAKWRIGHT/callback?ws={ws}", json={"outcome": "confirmed", "by": "pat"})
    client.post(f"/v1/holds/{hid}/decide?ws={ws}", json={"label": "clear", "reviewer": "pat"})
    client.post(f"/v1/holds/{hid}/decide?ws={ws}", json={"label": "clear", "reviewer": "lee"})
    undo = client.post(f"/v1/actions/{hid}/rollback?ws={ws}", json={}).json()
    assert undo["decision"] == "clear" and undo["restored"]
    v = {x["id"]: x for x in client.get(f"/v1/payables/vendors?ws={ws}").json()}["V-OAKWRIGHT"]
    assert v["bank"] == "Great Lakes Commercial ending 3318"
    paid = client.post(f"/v1/payables/runs?ws={ws}", json={"item": "clean"}).json()["results"][0]
    no = client.post(f"/v1/actions/{paid['trace'][1]['action_id']}/rollback?ws={ws}", json={}).json()
    assert no["decision"] == "deny" and "can't be undone" in no["reasons"][0]


def test_erasure_removes_rollback_images_that_name_the_person(client):  # noqa: F811
    from customs import db
    ws = new_ws(client)
    r = client.post(f"/v1/runs?ws={ws}", json={"prospects": "demo", "faults": []}).json()["results"][0]
    email = r["recipient"]["email"]
    out = client.post(f"/v1/subjects/{email}/erase?ws={ws}").json()
    assert out["verified_gone"] and not any(x.startswith("undo") for x in out["remaining"])


def test_rollback_removes_fields_the_write_added(client):  # noqa: F811
    ws = new_ws(client)
    r = run(client, ws, "linen")
    assert "last_received" in row(client, ws, "THR-LIN-NAT")
    out = client.post(f"/v1/actions/{r['trace'][1]['action_id']}/rollback?ws={ws}", json={}).json()
    assert out["restored"] and "last_received" not in row(client, ws, "THR-LIN-NAT")
