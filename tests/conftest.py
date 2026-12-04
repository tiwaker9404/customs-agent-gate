from datetime import datetime, timedelta, timezone

import pytest

from customs.crm import Contact, MemoryCRM
from customs.gateway import Customs
from customs.models import Action, Evidence, Recipient
from customs.policy import Policy

NOW = datetime.now(timezone.utc)


@pytest.fixture
def evidence():
    return [
        Evidence(id="formd", url="https://www.sec.gov/edgar/northwind-formd", kind="filing",
                 fetched_at=NOW - timedelta(days=2),
                 text="Northwind Freight raised $12,000,000 in a Series A round, per its Form D filed in September."),
        Evidence(id="team", url="https://northwind.example/team", kind="web", fetched_at=NOW - timedelta(days=1),
                 text="Our team\nDana Reyes, VP of Operations, leads dispatch.\nWe are hiring 4 dispatch engineers."),
    ]


@pytest.fixture
def crm():
    return MemoryCRM([Contact(email="dana@northwind.example", consented_purposes=["cold_outreach"])])


@pytest.fixture
def policy():
    return Policy(tenant="test", sender_domain="ashwin.dev", consent_required_countries=["DE"])


@pytest.fixture
def gate(policy, crm):
    return Customs(policy=policy, crm=crm)


@pytest.fixture
def make_action(evidence):
    def _make(body: str, **kw) -> Action:
        base = dict(
            tool="send_email",
            recipient=Recipient(name="Dana Reyes", email="dana@northwind.example", title="VP of Operations",
                                company="Northwind Freight", company_domain="northwind.example"),
            subject="Dispatch at Northwind",
            body=body,
            evidence=evidence,
            provenance={"to": "crm"},
        )
        base.update(kw)
        return Action(**base)
    return _make
