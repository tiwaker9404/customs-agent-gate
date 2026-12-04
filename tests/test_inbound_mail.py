import base64
import hashlib
import hmac
import json
import time

import httpx

from customs import inbound_mail
from tests.test_api import client  # noqa: F401
from customs.mailer import Mailer

SECRET = "whsec_" + base64.b64encode(b"k" * 24).decode()


def sign(body: bytes, ts: int | None = None) -> dict:
    ts = ts or int(time.time())
    sig = base64.b64encode(hmac.new(b"k" * 24, f"msg_1.{ts}.".encode() + body, hashlib.sha256).digest()).decode()
    return {"svix-id": "msg_1", "svix-timestamp": str(ts), "svix-signature": f"v1,{sig}"}


def test_signature_checks():
    body = b'{"type":"email.received"}'
    assert inbound_mail.verify(body, sign(body), SECRET)
    assert not inbound_mail.verify(body + b" ", sign(body), SECRET)
    assert not inbound_mail.verify(body, sign(body, ts=int(time.time()) - 3600), SECRET)
    assert not inbound_mail.verify(body, sign(body), None) or False


def test_reply_address_and_quotes(monkeypatch):
    monkeypatch.setenv("RESEND_INBOUND_DOMAIN", "abc123.resend.app")
    addr = Mailer.reply_address("3f9a01bc2d")
    assert addr == "reply+3f9a01bc2d@abc123.resend.app"
    assert inbound_mail.run_id_from(["Customs <" + addr + ">"]) == "3f9a01bc2d"
    assert inbound_mail.strip_quoted("Please remove me.\n\nOn Tue, Dana wrote:\n> Hi Dana") == "Please remove me."


def test_copy_carries_reply_to(monkeypatch):
    monkeypatch.setenv("RESEND_API_KEY", "re_x")
    monkeypatch.setenv("CUSTOMS_DELIVER_TO", "me@example.com")
    monkeypatch.setenv("RESEND_INBOUND_DOMAIN", "abc123.resend.app")
    seen = {}

    def h(req):
        seen.update(json.loads(req.content))
        return httpx.Response(200, json={"id": "e1"})

    Mailer(httpx.Client(transport=httpx.MockTransport(h))).deliver_copy("dana@n.example", "Hi", "Body", "a1", run_id="r1")
    assert seen["reply_to"] == "reply+r1@abc123.resend.app" and "Reply to this email" in seen["text"]


def test_webhook_files_a_real_reply_for_the_owner(monkeypatch):
    from fastapi.testclient import TestClient
    from customs import db
    from customs.api import create_app
    from customs.sources import Sources
    from customs.workspaces import Workspaces
    from tests.test_api import handler
    for k in ("GEMINI_API_KEY", "LLM_API_KEY", "LLM_BASE_URL", "GROQ_API_KEY", "RESEND_API_KEY", "HUBSPOT_ACCESS_TOKEN"):
        monkeypatch.delenv(k, raising=False)
    OWNER = "own_test0000000000"
    monkeypatch.setenv("CUSTOMS_OWNER_WORKSPACE", OWNER)
    monkeypatch.setenv("RESEND_WEBHOOK_SECRET", SECRET)
    monkeypatch.setattr("customs.toolbox.Sources", lambda: Sources(httpx.Client(transport=httpx.MockTransport(handler))))
    client = TestClient(create_app(Workspaces(db.make_engine("sqlite://"))))
    first = client.post(f"/v1/runs?ws={OWNER}", json={"prospects": "demo"}).json()["results"][0]
    monkeypatch.setattr(inbound_mail, "fetch_text", lambda _id, client=None: (
        "Not my area, please talk to priya.shah@" + first["recipient"]["company_domain"]
        + " instead.\n\nOn Mon, Ashwin wrote:\n> Hi"))
    body = json.dumps({"type": "email.received", "data": {"email_id": "in_1", "from": "me@example.com",
                                                          "to": [f"reply+{first['run_id']}@abc123.resend.app"]}}).encode()
    r = client.post("/v1/inbound/resend", content=body, headers={**sign(body), "content-type": "application/json"}).json()
    assert r["category"] == "referral" and r["decision"] == "clear"
    assert client.post("/v1/inbound/resend", content=body, headers={"content-type": "application/json"}).status_code == 401


def test_reply_rules_never_miss_a_tuned_opt_out_and_the_report_is_honest(client):
    r = client.get("/v1/evals/replies?ws=" + client.post("/v1/workspaces", json={"name": "x"}).json()["workspace"]).json()
    assert r["replies"]["correct"] == r["replies"]["cases"]
    assert r["replies"]["stop_caught"] == r["replies"]["stops"] and r["replies"]["false_stops"] == 0
    assert r["replies_heldout"]["cases"] == 21  # scored as is; the rules alone miss plenty here, by design
