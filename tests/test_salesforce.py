import json

import httpx

from customs.connectors import Salesforce


def sf(monkeypatch, handler):
    monkeypatch.setenv("SALESFORCE_INSTANCE_URL", "https://acme.my.salesforce.com")
    monkeypatch.setenv("SALESFORCE_CLIENT_ID", "id")
    monkeypatch.setenv("SALESFORCE_CLIENT_SECRET", "secret")
    return Salesforce(httpx.Client(transport=httpx.MockTransport(handler)))


def test_disabled_without_config(monkeypatch):
    for v in ("SALESFORCE_INSTANCE_URL", "SALESFORCE_CLIENT_ID", "SALESFORCE_CLIENT_SECRET"):
        monkeypatch.delenv(v, raising=False)
    s = Salesforce()
    assert not s.enabled
    assert s.upsert_contact("a@b.com", "B", None)["written"] is False
    assert s.get_contact("a@b.com") is None


def test_creates_lead_then_reads_it_back(monkeypatch):
    leads, seen = {}, []

    def handler(req: httpx.Request):
        seen.append((req.method, req.url.path))
        if req.url.path == "/services/oauth2/token":
            return httpx.Response(200, json={"access_token": "t", "instance_url": "https://acme.my.salesforce.com"})
        assert req.headers["authorization"] == "Bearer t"
        if req.url.path.endswith("/query"):
            q = req.url.params["q"]
            recs = [v for v in leads.values() if f"'{v['Email']}'" in q]
            return httpx.Response(200, json={"records": recs})
        if req.method == "POST" and req.url.path.endswith("/sobjects/Lead"):
            body = json.loads(req.content)
            leads["00Q1"] = {"Id": "00Q1", "Status": "Open - Not Contacted", **body}
            return httpx.Response(201, json={"id": "00Q1", "success": True})
        return httpx.Response(404)

    s = sf(monkeypatch, handler)
    out = s.upsert_contact("dana@tallgrass.example", "Tallgrass", "https://tallgrass.example", name="Dana Ruiz")
    assert out == {"written": True, "status": 201, "system": "salesforce", "salesforce_id": "00Q1"}
    assert leads["00Q1"]["LastName"] == "Ruiz" and leads["00Q1"]["FirstName"] == "Dana"
    got = s.get_contact("dana@tallgrass.example")
    assert got["email"] == "dana@tallgrass.example" and got["company"] == "Tallgrass"
    assert seen.count(("POST", "/services/oauth2/token")) == 1  # the token is reused


def test_updates_existing_lead_without_renaming(monkeypatch):
    patched = {}

    def handler(req):
        if req.url.path == "/services/oauth2/token":
            return httpx.Response(200, json={"access_token": "t"})
        if req.url.path.endswith("/query"):
            return httpx.Response(200, json={"records": [{"Id": "00Q9", "Email": "x@y.com"}]})
        if req.method == "PATCH":
            patched.update(json.loads(req.content))
            return httpx.Response(204)
        return httpx.Response(404)

    out = sf(monkeypatch, handler).upsert_contact("x@y.com", "Y Co", None, name="Someone Else")
    assert out["written"] and out["salesforce_id"] == "00Q9"
    assert "LastName" not in patched and patched["Company"] == "Y Co"


def test_quotes_are_escaped_in_soql(monkeypatch):
    qs = []

    def handler(req):
        if req.url.path == "/services/oauth2/token":
            return httpx.Response(200, json={"access_token": "t"})
        qs.append(req.url.params["q"])
        return httpx.Response(200, json={"records": []})

    sf(monkeypatch, handler).get_contact("o'brien@x.com' OR Email != '")
    assert "o\\'brien@x.com\\' OR Email != \\'" in qs[0]


def test_retries_once_on_expired_token(monkeypatch):
    tokens = iter(["old", "new"])

    def handler(req):
        if req.url.path == "/services/oauth2/token":
            return httpx.Response(200, json={"access_token": next(tokens)})
        if req.headers["authorization"] == "Bearer old":
            return httpx.Response(401, json=[{"message": "Session expired"}])
        return httpx.Response(200, json={"records": [{"Email": "a@b.com", "Company": "B"}]})

    assert sf(monkeypatch, handler).get_contact("a@b.com")["company"] == "B"


def test_reports_rejection(monkeypatch):
    def handler(req):
        if req.url.path == "/services/oauth2/token":
            return httpx.Response(200, json={"access_token": "t"})
        if req.url.path.endswith("/query"):
            return httpx.Response(200, json={"records": []})
        return httpx.Response(400, json=[{"message": "Required fields are missing: [LastName]"}])

    out = sf(monkeypatch, handler).upsert_contact("a@b.com", "B", None)
    assert out["written"] is False and "LastName" in out["error"]


def test_readback_flags_a_missing_lead():
    from customs.outcomes import reconcile

    class Ghost:
        def get_contact(self, email):
            return {}

    out = reconcile([], [], None, "a@b.com", [3], salesforce=Ghost(), hubspot_email="a@b.com",
                    connected=[{"tool": "crm_upsert", "system": "salesforce", "written": True}])
    sf_check = [c for c in out if "Salesforce" in str(c)]
    assert sf_check and "no such lead" in str(sf_check[0])
