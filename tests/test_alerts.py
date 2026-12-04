"""Alerts: a person hears about holds, failed read-backs and uncleared actions, and alerts never change a ruling."""
import time

import pytest

from customs import alerts
from tests.test_api import client, new_ws  # noqa: F401  (fixture)


@pytest.fixture
def sent(monkeypatch):
    out = []
    monkeypatch.setattr(alerts, "send", lambda url, payload, client=None: (out.append((url, payload["text"])), (True, "HTTP 200"))[1])
    monkeypatch.setattr(alerts, "check_webhook", lambda url: None)  # the test host has no public DNS
    return out


def wait_for(out, n=1):
    for _ in range(50):
        if len(out) >= n:
            return
        time.sleep(0.02)


def test_a_hold_a_failed_readback_and_an_uncleared_report_each_alert(client, sent):
    ws = new_ws(client)
    hook = "https://hooks.slack.com/services/T000/B000/abcdefgh1234"
    r = client.put(f"/v1/alerts?ws={ws}", json={"webhook": hook})
    assert r.json()["webhook"] == "https://hooks.slack.com/…1234"   # the secret part is never shown back
    client.post(f"/v1/inspect?ws={ws}", json={"tool": "send_email", "agent_id": "gtm-agent", "provenance": {"to": "crm"},
                "body": "Hi", "recipient": {"email": "dana@gmail.com", "company_domain": "northwind.example"}})
    wait_for(sent, 1)
    assert "held an action for dana@gmail.com" in sent[0][1] and "personal email domain" in sent[0][1]
    client.post(f"/v1/runs?ws={ws}", json={"prospects": "demo", "faults": ["silent_crm_failure"]})
    wait_for(sent, 2)
    assert any("read-back failed" in t for _, t in sent)
    client.post(f"/v1/actions/nope/done?ws={ws}", json={"ok": True})
    wait_for(sent, 3)
    assert any("never cleared" in t for _, t in sent)
    assert client.post(f"/v1/alerts/test?ws={ws}").json()["ok"] is True


def test_webhooks_must_be_public_https_and_the_demo_is_read_only(client):
    ws = new_ws(client)
    assert client.put(f"/v1/alerts?ws={ws}", json={"webhook": "http://hooks.slack.com/x"}).status_code == 422
    assert client.put(f"/v1/alerts?ws={ws}", json={"webhook": "https://127.0.0.1/x"}).status_code == 422
    assert client.put("/v1/alerts?ws=demo", json={"webhook": "https://hooks.slack.com/x"}).status_code == 403


def test_an_unreachable_webhook_never_changes_a_ruling(client, monkeypatch):
    ws = new_ws(client)
    monkeypatch.setattr(alerts, "check_webhook", lambda url: None)
    client.put(f"/v1/alerts?ws={ws}", json={"webhook": "https://hooks.invalid/x"})
    v = client.post(f"/v1/inspect?ws={ws}", json={"tool": "send_email", "agent_id": "gtm-agent", "provenance": {"to": "crm"},
                    "body": "Hi", "recipient": {"email": "dana@gmail.com", "company_domain": "northwind.example"}}).json()
    assert v["decision"] == "hold"
