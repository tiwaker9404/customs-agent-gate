"""Audit export: every record entry, signed, in order, with retries and nothing lost."""
import json

import httpx
import pytest
import yaml

from customs import export
from tests.test_api import client, new_ws  # noqa: F401


class Receiver:
    def __init__(self, fail_first=0, status=500):
        self.got, self.fail_first, self.status = [], fail_first, status

    def __call__(self, req: httpx.Request):
        if self.fail_first:
            self.fail_first -= 1
            return httpx.Response(self.status, text="down")
        self.got.append(req)
        return httpx.Response(200, json={"ok": True})


def setup(client, monkeypatch, receiver, **cfg):  # noqa: F811
    monkeypatch.setenv("CUSTOMS_EXPORT_ALLOW_PRIVATE", "1")
    ws = new_ws(client)
    spaces = client.app.state.spaces if hasattr(client.app.state, "spaces") else None
    doc = yaml.safe_load(client.get(f"/v1/policy?ws={ws}").text)
    doc["audit_export"] = {"url": "https://siem.example/customs", **cfg}
    assert client.put(f"/v1/policy?ws={ws}&confirm=true", content=yaml.safe_dump(doc)).status_code == 200
    return ws, spaces


@pytest.fixture
def exp(client):  # noqa: F811
    from customs.api import create_app  # noqa: F401
    ex = next(r.endpoint for r in client.app.routes if getattr(r, "path", "") == "/v1/audit/export")
    spaces = ex.__closure__ and next(c.cell_contents for c in ex.__closure__ if hasattr(c.cell_contents, "exporter"))
    return spaces.exporter


def drain(ex, ws):
    for _ in range(50):
        if ex.deliver(ws) is None:
            return


def test_entries_arrive_signed_in_order_and_the_signature_verifies(client, monkeypatch, exp):  # noqa: F811
    rx = Receiver()
    exp.autostart = False
    exp.http = httpx.Client(transport=httpx.MockTransport(rx))
    ws, _ = setup(client, monkeypatch, rx, batch=3)
    secret = client.post(f"/v1/audit/export/secret?ws={ws}").json()["secret"]
    client.post(f"/v1/support/runs?ws={ws}", json={"ticket": "damaged", "faults": ["over_refund"]})
    drain(exp, ws)
    events = [e for r in rx.got for e in json.loads(r.content)["events"]]
    seqs = [e["seq"] for e in events]
    assert seqs == list(range(1, len(seqs) + 1)) and len(seqs) >= 3  # every entry, in order, none twice
    assert any(e["decision"] == "policy_change" for e in events) and any(e["decision"] == "deny" for e in events)
    for r in rx.got:
        assert export.verify(secret, r.content, r.headers["Customs-Signature"])
        assert not export.verify("wrong", r.content, r.headers["Customs-Signature"])
    import re
    assert not re.search(r"[\w.+-]+@[\w-]+\.[a-z]{2,}", json.dumps(events))  # fingerprints, never addresses
    st = client.get(f"/v1/audit/export?ws={ws}").json()
    assert st["behind"] == 0 and st["delivered_through"] == seqs[-1] and "siem.example" in st["url"]


def test_a_down_receiver_is_retried_then_set_aside_and_replayable(client, monkeypatch, exp):  # noqa: F811
    rx = Receiver(fail_first=2)
    exp.autostart = False
    exp.http = httpx.Client(transport=httpx.MockTransport(rx))
    ws, _ = setup(client, monkeypatch, rx, batch=100, max_attempts=3)
    assert exp.deliver(ws) > 0 and exp.state(ws)["attempts"] == 1  # backs off
    exp.deliver(ws)
    assert exp.state(ws)["attempts"] == 2 and rx.got == []
    exp.deliver(ws)  # third try works: nothing lost
    assert len(rx.got) == 1 and exp.state(ws)["attempts"] == 0
    rx.fail_first = 10
    client.post(f"/v1/contacts?ws={ws}", json={"email": "x@acme.example", "opted_out": True})
    client.post(f"/v1/inspect?ws={ws}", json={"tool": "send_email", "agent_id": "gtm-agent",
                "recipient": {"email": "x@acme.example", "company_domain": "acme.example"}, "subject": "hi", "body": "Worth a call?"})
    for _ in range(3):
        exp.deliver(ws)
    st = client.get(f"/v1/audit/export?ws={ws}").json()
    assert len(st["set_aside"]) == 1 and st["behind"] == 0 and "HTTP 500" in st["set_aside"][0]["error"]
    rx.fail_first = 0
    exp.autostart = False
    client.post(f"/v1/audit/export/replay?ws={ws}&from_seq={st['set_aside'][0]['from_seq']}")
    drain(exp, ws)
    assert client.get(f"/v1/audit/export?ws={ws}").json()["set_aside"] == []
    assert len(rx.got) == 2


def test_splunk_and_datadog_formats_carry_their_auth_header(client, monkeypatch, exp):  # noqa: F811
    for fmt, header, prefix in (("splunk", "Authorization", "Splunk "), ("datadog", "DD-API-KEY", "")):
        rx = Receiver()
        exp.autostart = False
        exp.http = httpx.Client(transport=httpx.MockTransport(rx))
        ws, _ = setup(client, monkeypatch, rx, format=fmt)
        client.post(f"/v1/audit/export/secret?ws={ws}", json={"auth": "tok-123"})
        drain(exp, ws)
        r = rx.got[0]
        assert r.headers[header] == prefix + "tok-123" and "Customs-Signature" in r.headers
        body = r.content.decode()
        if fmt == "splunk":
            assert json.loads(body.splitlines()[0])["sourcetype"] == "customs:audit"
        else:
            assert json.loads(body)[0]["ddsource"] == "customs"
        assert "tok-123" not in json.dumps(client.get(f"/v1/audit/export?ws={ws}").json())


def test_internal_addresses_are_refused_in_the_rules(client, monkeypatch):  # noqa: F811
    monkeypatch.delenv("CUSTOMS_EXPORT_ALLOW_PRIVATE", raising=False)
    monkeypatch.delenv("CUSTOMS_ALLOW_PRIVATE_FETCH", raising=False)
    ws = new_ws(client)
    doc = yaml.safe_load(client.get(f"/v1/policy?ws={ws}").text)
    doc["audit_export"] = {"url": "https://127.0.0.1/collect"}
    assert client.put(f"/v1/policy?ws={ws}&confirm=true", content=yaml.safe_dump(doc)).status_code == 422
    assert export.verify("s", b"x", export.sign("s", b"x", t=1000), now=5000) is False  # too old: a replay
