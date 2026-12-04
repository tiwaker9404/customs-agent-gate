"""Record of processing (GDPR Art. 30) and per-agent risk, generated from the rules."""
import yaml

from tests.test_api import client, new_ws  # noqa: F401


def test_record_lists_every_agent_purpose_with_the_fields_it_may_read(client):  # noqa: F811
    ws = new_ws(client)
    r = client.get(f"/v1/privacy/ropa?ws={ws}").json()
    ids = {a["id"] for a in r["activities"]}
    assert {"gtm-agent:cold_outreach", "support-agent:support", "ap-agent:payables", "content-agent:marketing_content"} <= ids
    support = next(a for a in r["activities"] if a["id"] == "support-agent:support")
    assert "Payment card (last digits)" in support["categories"] and "Art. 6(1)(b)" in support["lawful_basis"]
    assert any("Two-person approval" in m for m in r["security_measures"])
    risk = {x["agent"]: x for x in r["risk"]}
    assert risk["support-agent"]["dpia_likely_required"] and risk["support-agent"]["inherent"] == "High"
    assert risk["ops-agent"]["personal_data"] is False and risk["ops-agent"]["inherent"] == "None"
    assert any(g["fix"].startswith("retention_days") for g in r["gaps"])


def test_a_rule_change_changes_the_record_and_says_what_changed(client):  # noqa: F811
    ws = new_ws(client)
    doc = yaml.safe_load(client.get(f"/v1/policy?ws={ws}").text)
    doc["agents"]["renewals-agent"] = {"tools": ["crm_upsert"], "purposes": ["account_management"]}
    doc["retention_days"] = 365
    doc["shadow"] = ["support-agent"]
    assert client.put(f"/v1/policy?ws={ws}&confirm=true", content=yaml.safe_dump(doc)).status_code == 200
    r = client.get(f"/v1/privacy/ropa?ws={ws}").json()
    ch = r["changes_since_previous"]["changes"]
    assert any("New activity: renewals-agent" in c for c in ch) and "Retention changed" in ch
    renew = next(x for x in r["risk"] if x["agent"] == "renewals-agent")
    assert any("isn't described" in g["gap"] for g in renew["gaps"])  # no lawful basis on record yet
    sup = next(x for x in r["risk"] if x["agent"] == "support-agent")
    assert not sup["enforced"] and sup["residual"] == sup["inherent"]  # watching takes no risk off
    assert not any(g["fix"].startswith("retention_days") for g in r["gaps"])
    old = client.get(f"/v1/privacy/ropa?ws={ws}&version=1").json()
    assert "account_management" not in {a["purpose"] for a in old["activities"]}
    assert client.get(f"/v1/privacy/ropa?ws={ws}&version=99").status_code == 404


def test_markdown_export_and_described_purposes(client):  # noqa: F811
    ws = new_ws(client)
    doc = yaml.safe_load(client.get(f"/v1/policy?ws={ws}").text)
    doc["controller"] = {"name": "Acme Ltd", "contact": "privacy@acme.example"}
    doc["agents"]["renewals-agent"] = {"tools": ["crm_upsert"], "purposes": ["account_management"]}
    doc["processing"] = {"account_management": {"name": "Renewals", "subjects": ["Current customers"],
                                                "basis": "Contract, Art. 6(1)(b)"}}
    client.put(f"/v1/policy?ws={ws}&confirm=true", content=yaml.safe_dump(doc))
    md = client.get(f"/v1/privacy/ropa?ws={ws}&format=md")
    assert md.headers["content-type"].startswith("text/markdown")
    assert "# Record of processing activities" in md.text and "Acme Ltd" in md.text and "### Renewals" in md.text
    r = client.get(f"/v1/privacy/ropa?ws={ws}").json()
    renew = next(x for x in r["risk"] if x["agent"] == "renewals-agent")
    assert not any("isn't described" in g["gap"] for g in renew["gaps"])
    assert not any("controller contact" in g["gap"] for g in r["gaps"])
