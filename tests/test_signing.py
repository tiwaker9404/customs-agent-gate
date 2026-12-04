from customs import signing
from customs.models import Action, Decision, Recipient, Verdict


def act(body="Hi Dana, quick question."):
    return Action(tool="send_email", agent_id="gtm-agent", recipient=Recipient(email="Dana@tallgrass.example"),
                  subject="Fleets", body=body)


def ruling(decision=Decision.CLEAR):
    return Verdict(action_id="a1", decision=decision, findings=[], policy_version="ws@3", latency_ms=1.0)


def test_clearance_verifies_for_exactly_what_cleared():
    tok = signing.clearance(act(), ruling())
    ok = signing.verify(tok, tool="send_email", to="dana@tallgrass.example", subject="Fleets", body="Hi Dana, quick question.")
    assert ok["ok"] and ok["claims"]["sub"] == "a1" and ok["claims"]["policy"] == "3"
    assert "Dana" not in tok and "tallgrass" not in signing._unb64(tok.split(".")[1]).decode()  # hashes only


def test_changed_text_recipient_or_tool_fails():
    tok = signing.clearance(act(), ruling())
    assert not signing.verify(tok, body="Hi Dana, congrats on the $40M.")["ok"]
    assert "different recipient" in signing.verify(tok, to="someone@else.example")["reason"]
    assert not signing.verify(tok, tool="crm_upsert")["ok"]


def test_forged_and_expired_fail():
    tok = signing.clearance(act(), ruling())
    h, c, s = tok.split(".")
    flipped = s[:10] + ("A" if s[10] != "A" else "B") + s[11:]
    assert not signing.verify(f"{h}.{c}.{flipped}")["ok"]
    assert "expired" in signing.verify(tok, now=10**12)["reason"]
    assert not signing.verify("not-a-token")["ok"]


def test_jwks_is_valid_ed25519():
    k = signing.jwks()["keys"][0]
    assert k["kty"] == "OKP" and k["crv"] == "Ed25519" and len(signing._unb64(k["x"])) == 32


from tests.test_api import client, new_ws  # noqa: E402,F401  (the API test client fixture)


def test_api_clear_ruling_carries_a_clearance(client):  # noqa: F811
    ws = new_ws(client)
    a = {"id": "s1", "tool": "send_email", "agent_id": "gtm-agent",
         "recipient": {"email": "dana@tallgrass.example", "company_domain": "tallgrass.example"},
         "provenance": {"to": "crm"}, "body": "Hi Dana, quick question about your fleet.", "evidence": []}
    v = client.post(f"/v1/inspect?ws={ws}", json=a).json()
    if v["decision"] != "clear":
        assert v["clearance"] is None
        return
    chk = client.post("/v1/clearances/verify", json={"clearance": v["clearance"], "tool": "send_email",
                                                      "to": "dana@tallgrass.example", "body": a["body"]}).json()
    assert chk["ok"]
    assert client.get("/.well-known/customs-keys.json").json()["keys"][0]["kid"] == signing.key_id()
    audit = client.get(f"/v1/audit?ws={ws}").json()
    assert "clearance" not in str(audit)


# --- rotation: new tokens use the new key, old ones keep verifying by kid ---------------------------------------
NEW = "11" * 32
OLD = "22" * 32


def test_rotation_keeps_old_clearances_and_certificates_verifying(monkeypatch):
    monkeypatch.setenv("CUSTOMS_SIGNING_KEY", OLD)
    monkeypatch.delenv("CUSTOMS_SIGNING_KEYS_PREVIOUS", raising=False)
    old_tok, old_kid = signing.clearance(act(), ruling()), signing.key_id()
    cert = signing.erasure_certificate({"subject_id": "subj_x", "verified_gone": True}, workspace="ws")
    monkeypatch.setenv("CUSTOMS_SIGNING_KEY", NEW)
    monkeypatch.setenv("CUSTOMS_SIGNING_KEYS_PREVIOUS", OLD)
    new_tok = signing.clearance(act(), ruling())
    assert signing.key_id() != old_kid and signing.jwks()["keys"][0]["kid"] == signing.key_id()  # current first
    assert {k["kid"] for k in signing.jwks()["keys"]} == {old_kid, signing.key_id()}
    assert signing.verify(old_tok, body="Hi Dana, quick question.")["ok"]  # issued before the rotation
    assert signing.verify(new_tok, body="Hi Dana, quick question.")["ok"]
    assert signing.verify_erasure_certificate(cert)["ok"]
    monkeypatch.setenv("CUSTOMS_SIGNING_KEYS_PREVIOUS", "")  # the old key retired: its tokens stop verifying
    assert not signing.verify(old_tok)["ok"] and not signing.verify_erasure_certificate(cert)["ok"]
    assert signing.verify(new_tok)["ok"]


def test_a_token_naming_an_unknown_key_fails_and_the_derived_key_can_stay_verifying(monkeypatch):
    monkeypatch.delenv("CUSTOMS_SIGNING_KEY", raising=False)
    monkeypatch.delenv("CUSTOMS_SIGNING_KEYS_PREVIOUS", raising=False)
    assert signing.is_derived()
    from_derived = signing.clearance(act(), ruling())
    monkeypatch.setenv("CUSTOMS_SIGNING_KEY", NEW)                 # production gets its own key...
    monkeypatch.setenv("CUSTOMS_SIGNING_KEYS_PREVIOUS", "derived")  # ...and the old derived one keeps verifying
    assert not signing.is_derived() and signing.verify(from_derived)["ok"]
    h, c, s = from_derived.split(".")
    import json
    forged_h = signing._b64(json.dumps({"alg": "EdDSA", "typ": "JWT", "kid": "nope"}).encode())
    assert not signing.verify(f"{forged_h}.{c}.{s}")["ok"]


def test_jwks_endpoint_lists_every_key(monkeypatch):
    from tests.test_api import client as _  # noqa: F401
    from fastapi.testclient import TestClient
    from customs import db
    from customs.api import create_app
    from customs.workspaces import Workspaces
    monkeypatch.setenv("CUSTOMS_SIGNING_KEY", NEW)
    monkeypatch.setenv("CUSTOMS_SIGNING_KEYS_PREVIOUS", f"{OLD},derived")
    with TestClient(create_app(Workspaces(db.make_engine("sqlite://")))) as c:
        keys = c.get("/.well-known/customs-keys.json").json()["keys"]
    assert len(keys) == 3 and keys[0]["kid"] == signing.key_id()
