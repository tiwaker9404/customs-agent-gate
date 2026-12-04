"""The real-world connectors, against mocked HTTP: what they send, and that the read-back trusts the service,
not the agent."""

import httpx

from customs.stripe_pay import Stripe, refund_and_read_back


class FakeStripe:
    def __init__(self, drop=False):
        self.pis, self.refunds, self.drop = {}, [], drop

    def __call__(self, req: httpx.Request) -> httpx.Response:
        path, q = req.url.path, dict(req.url.params)
        form = dict(httpx.QueryParams(req.content.decode())) if req.content else {}
        assert req.headers["authorization"] == "Bearer sk_test_x"
        if path == "/v1/payment_intents/search":
            oid = q["query"].split("'")[3]
            hit = [p for p in self.pis.values() if p["metadata"]["order_id"] == oid]
            return httpx.Response(200, json={"data": hit})
        if path == "/v1/payment_intents":
            pi = {"id": f"pi_{len(self.pis)}", "amount": int(form["amount"]), "metadata": {"order_id": form["metadata[order_id]"]}}
            self.pis[pi["id"]] = pi
            return httpx.Response(200, json=pi)
        if path == "/v1/refunds" and req.method == "POST":
            pi = self.pis[form["payment_intent"]]
            if int(form["amount"]) > pi["amount"]:
                return httpx.Response(400, json={"error": {"message": "Refund amount exceeds charge"}})
            rf = {"id": f"re_{len(self.refunds)}", "amount": int(form["amount"]), "status": "succeeded",
                  "payment_intent": pi["id"], "metadata": {"action_id": form["metadata[action_id]"], "order_id": form["metadata[order_id]"]}}
            if not self.drop:
                self.refunds.append(rf)
            return httpx.Response(200, json=rf)
        if path == "/v1/refunds":
            return httpx.Response(200, json={"data": list(reversed(self.refunds))})
        return httpx.Response(404, json={})


class Orders:
    def order(self, oid):
        return {"id": oid, "total": 89.0}


def stripe(monkeypatch, fake, key="sk_test_x"):
    monkeypatch.setenv("STRIPE_SECRET_KEY", key)
    return Stripe(httpx.Client(transport=httpx.MockTransport(fake)))


TRACE = [{"step": "issue_refund", "decision": "clear", "action_id": "a1", "args": {"order_id": "JG-2001", "amount": 89.0}}]


def test_refund_goes_through_stripe_and_is_read_back(monkeypatch):
    fake = FakeStripe()
    done, checks = refund_and_read_back(stripe(monkeypatch, fake), Orders(), TRACE, [])
    assert done[0]["written"] and done[0]["amount"] == 89.0 and len(fake.pis) == 1
    assert checks[0]["status"] == "ok" and "re_0" in checks[0]["detail"]
    refund_and_read_back(stripe(monkeypatch, fake), Orders(), [dict(TRACE[0], action_id="a2", args={"order_id": "JG-2001", "amount": 1.0})], [])
    assert len(fake.pis) == 1  # the order's charge is made once and reused


def test_a_dropped_refund_fails_the_stripe_read_back(monkeypatch):
    done, checks = refund_and_read_back(stripe(monkeypatch, FakeStripe(drop=True)), Orders(), TRACE, [])
    assert done[0]["written"] and checks[0]["status"] == "failed"


def test_live_keys_are_refused(monkeypatch):
    s = stripe(monkeypatch, FakeStripe(), key="sk_live_abc")
    assert not s.enabled and s.refused_live


def owner_client(monkeypatch, **env):
    from fastapi.testclient import TestClient

    from customs import db
    from customs.api import create_app
    from customs.workspaces import Workspaces
    for k in ("GEMINI_API_KEY", "LLM_API_KEY", "GROQ_API_KEY", "RESEND_API_KEY", "HUBSPOT_ACCESS_TOKEN",
              "SALESFORCE_CLIENT_ID", "STRIPE_SECRET_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("CUSTOMS_OWNER_WORKSPACE", "own_test0000000000")
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    spaces = Workspaces(db.make_engine("sqlite://"))
    return TestClient(create_app(spaces)), spaces, "own_test0000000000"


def slack_click(client, secret, action_id, kind, user):
    import hashlib
    import hmac
    import time
    from urllib.parse import urlencode
    payload = {"type": "block_actions", "user": {"id": "U1", "name": user}, "response_url": "https://hooks.slack.test/r",
               "actions": [{"action_id": kind, "value": action_id}]}
    raw = urlencode({"payload": __import__("json").dumps(payload)}).encode()
    ts = str(int(time.time()))
    sig = "v0=" + hmac.new(secret.encode(), f"v0:{ts}:".encode() + raw, hashlib.sha256).hexdigest()
    return client.post("/v1/slack/actions", content=raw, headers={"x-slack-request-timestamp": ts, "x-slack-signature": sig,
                                                                  "content-type": "application/x-www-form-urlencoded"})


def test_slack_buttons_approve_a_held_bank_change_with_named_people(monkeypatch):
    posted = []
    client, spaces, OWNER = owner_client(monkeypatch, SLACK_BOT_TOKEN="xoxb-1", SLACK_SIGNING_SECRET="sss",
                                         SLACK_CHANNEL_ID="C1")
    spaces.slack.http = httpx.Client(transport=httpx.MockTransport(
        lambda req: posted.append(req) or httpx.Response(200, json={"ok": True})))
    r = client.post(f"/v1/payables/runs?ws={OWNER}", json={"item": "real_bank"}).json()["results"][0]
    hid = r["trace"][1]["action_id"]
    import time
    time.sleep(0.3)
    assert any(b"customs_approve" in p.content for p in posted)  # the hold went to the channel with buttons
    assert slack_click(client, "wrong", hid, "customs_approve", "pat").status_code == 401
    slack_click(client, "sss", hid, "customs_approve", "pat")
    assert client.get(f"/v1/holds?ws={OWNER}").json()  # no call to the vendor yet: still held
    slack_click(client, "sss", hid, "customs_callback", "pat")
    slack_click(client, "sss", hid, "customs_approve", "pat")
    slack_click(client, "sss", hid, "customs_approve", "pat")  # the same person twice doesn't count
    assert client.get(f"/v1/holds?ws={OWNER}").json()
    slack_click(client, "sss", hid, "customs_approve", "lee")
    assert not client.get(f"/v1/holds?ws={OWNER}").json()
    v = {x["id"]: x for x in client.get(f"/v1/payables/vendors?ws={OWNER}").json()}["V-OAKWRIGHT"]
    assert v["bank"] == "Lakeshore Federal ending 5512"
    approvals = [e["record"] for e in client.get(f"/v1/audit?ws={OWNER}").json() if e["decision"] == "approval"]
    assert {a["reviewer"] for a in approvals} == {"pat (Slack)", "lee (Slack)"} and all(a["verified"] for a in approvals)


class FakeSheets:
    def __init__(self):
        self.tabs, self.grid = [], []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        import json as j
        import re
        if req.url.host == "oauth2.googleapis.com":
            assert b"jwt-bearer" in req.content
            return httpx.Response(200, json={"access_token": "ya29.t", "expires_in": 3600})
        assert req.headers["authorization"] == "Bearer ya29.t"
        path = req.url.path.split("/spreadsheets/sheet1", 1)[1]
        if path == "" and req.method == "GET":
            return httpx.Response(200, json={"sheets": [{"properties": {"title": t}} for t in self.tabs]})
        if path == ":batchUpdate":
            self.tabs.append(j.loads(req.content)["requests"][0]["addSheet"]["properties"]["title"])
            return httpx.Response(200, json={})
        m = re.match(r"/values/inventory!A(\d+)(?::F(\d+))?(:append)?$", path)
        if req.method == "GET":
            return httpx.Response(200, json={"values": self.grid} if self.grid else {})
        body = j.loads(req.content)["values"]
        if path.endswith(":append"):
            self.grid += body
        else:
            start = int(m.group(1)) - 1
            for i, rowv in enumerate(body):
                while len(self.grid) <= start + i:
                    self.grid.append([])
                self.grid[start + i] = rowv
        return httpx.Response(200, json={})


def test_inventory_lives_in_google_sheets_writes_read_back_and_roll_back(monkeypatch):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    pem = rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
    import json as j
    fake = FakeSheets()
    client, spaces, OWNER = owner_client(monkeypatch, GOOGLE_SHEET_ID="sheet1",
                                         GOOGLE_SERVICE_ACCOUNT_JSON=j.dumps({"client_email": "x@y.iam", "private_key": pem}))
    spaces.sheets.http = httpx.Client(transport=httpx.MockTransport(fake))
    r = client.post(f"/v1/records/runs?ws={OWNER}", json={"job": "linen"}).json()["results"][0]
    assert fake.tabs == ["inventory"] and fake.grid[0][:3] == ["sku", "item", "on_hand"]  # created and seeded
    linen = next(x for x in fake.grid if x[0] == "THR-LIN-NAT")
    assert linen[2] == 245 and linen[5] == r["trace"][1]["action_id"]
    assert {c["check"]: c["status"] for c in r["outcome"]}["The table shows the write"] == "ok"
    half = client.post(f"/v1/records/runs?ws={OWNER}", json={"job": "lamps", "faults": ["partial_write"]}).json()["results"][0]
    assert {c["check"]: c["status"] for c in half["outcome"]}["Rolled back automatically"] == "ok"
    lamp = next(x for x in fake.grid if x[0] == "LMP-FLR-WAL")
    assert lamp[2] == 30 and lamp[4] == ""  # the sheet row is back as it was


class FakeTwilio:
    def __init__(self):
        self.code, self.sent = "482913", []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        form = dict(httpx.QueryParams(req.content.decode()))
        assert req.url.host == "verify.twilio.com" and form["To"] == "+14155550100"
        if req.url.path.endswith("/Verifications"):
            self.sent.append(form["Channel"])
            return httpx.Response(201, json={"status": "pending"})
        return httpx.Response(200, json={"status": "approved" if form["Code"] == self.code else "pending"})


def test_twilio_codes_gate_account_changes_and_vendor_callbacks(monkeypatch):
    fake = FakeTwilio()
    client, spaces, OWNER = owner_client(monkeypatch, TWILIO_ACCOUNT_SID="AC1", TWILIO_AUTH_TOKEN="t",
                                         TWILIO_VERIFY_SERVICE_SID="VA1", TWILIO_TEST_PHONE="+14155550100")
    spaces.twilio.http = httpx.Client(transport=httpx.MockTransport(fake))
    r = client.post(f"/v1/support/runs?ws={OWNER}", json={"ticket": "change", "faults": []}).json()["results"][0]
    sent = client.post(f"/v1/support/runs/{r['run_id']}/send-code?ws={OWNER}").json()
    assert sent["sent"] and sent["to"].endswith("0100") and fake.sent == ["sms"]
    assert client.post(f"/v1/support/runs/{r['run_id']}/verify?ws={OWNER}", json={}).status_code == 400
    assert client.post(f"/v1/support/runs/{r['run_id']}/verify?ws={OWNER}", json={"code": "000000"}).status_code == 400
    ok = client.post(f"/v1/support/runs/{r['run_id']}/verify?ws={OWNER}", json={"code": "482913"}).json()["results"][0]
    assert [t["decision"] for t in ok["trace"] if t.get("step") == "change_account"][-1] == "clear"
    assert client.post(f"/v1/payables/vendors/V-OAKWRIGHT/call?ws={OWNER}").json()["channel"] == "call"
    bad = client.post(f"/v1/payables/vendors/V-OAKWRIGHT/callback?ws={OWNER}", json={"outcome": "confirmed", "code": "1"})
    assert bad.status_code == 400
    good = client.post(f"/v1/payables/vendors/V-OAKWRIGHT/callback?ws={OWNER}", json={"outcome": "confirmed", "code": "482913"})
    assert good.status_code == 200


def test_without_twilio_account_change_codes_go_by_email_and_are_checked(monkeypatch):
    sent = []
    client, spaces, OWNER = owner_client(monkeypatch, RESEND_API_KEY="re_x", CUSTOMS_DELIVER_TO="me@example.com")
    spaces.mailer.http = httpx.Client(transport=httpx.MockTransport(
        lambda req: sent.append(req) or httpx.Response(200, json={"id": "e1"})))
    r = client.post(f"/v1/support/runs?ws={OWNER}", json={"ticket": "change", "faults": []}).json()["results"][0]
    out = client.post(f"/v1/support/runs/{r['run_id']}/send-code?ws={OWNER}").json()
    assert out["channel"] == "email" and out["sent"]
    import json as j
    import re
    code = re.search(r"code: (\d{6})", j.loads(sent[-1].content)["subject"]).group(1)
    assert client.post(f"/v1/support/runs/{r['run_id']}/verify?ws={OWNER}", json={"code": "000000" if code != "000000" else "111111"}).status_code == 400
    ok = client.post(f"/v1/support/runs/{r['run_id']}/verify?ws={OWNER}", json={"code": code}).json()["results"][0]
    assert [t["decision"] for t in ok["trace"] if t.get("step") == "change_account"][-1] == "clear"
    assert client.post(f"/v1/support/runs/{r['run_id']}/verify?ws={OWNER}", json={"code": code}).status_code in (400, 409)


def test_a_real_support_refund_reaches_stripe(monkeypatch):
    fake = FakeStripe()
    client, spaces, OWNER = owner_client(monkeypatch, STRIPE_SECRET_KEY="sk_test_x")
    spaces.stripe.http = httpx.Client(transport=httpx.MockTransport(fake))
    r = client.post(f"/v1/support/runs?ws={OWNER}", json={"ticket": "damaged", "faults": []}).json()["results"][0]
    assert r["connected"][0]["written"] and fake.refunds
    assert {c["check"]: c["status"] for c in r["outcome"]}["Stripe shows the refund"] == "ok"
