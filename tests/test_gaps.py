"""Delegation, discovery, the second masking tier, run limits (Rule of Two) and the AI Act evidence pack."""

from __future__ import annotations

from customs import signing
from customs.data_access import mask
from customs.discovery import inventory
from customs.gateway import Customs
from customs.models import Action, Decision, Evidence, Recipient
from customs.policy import AgentScope, PersonScope, Policy, Session
from tests.test_api import client, new_ws  # noqa: F401  (client is a fixture)

DANA = Recipient(name="Dana Reyes", email="dana@northwind.example", company_domain="northwind.example")


def mail(**kw):
    base = dict(tool="send_email", agent_id="gtm-agent", recipient=DANA, provenance={"to": "user"}, subject="Hi",
                body="Quick question.")
    return Action(**{**base, **kw})


# --- Gap 1: who delegated it ---------------------------------------------------------------
def test_person_scope_is_intersected_with_agent_scope():
    pol = Policy(people={"ana@acme.example": PersonScope(tools=["send_email"]), "bo@acme.example": PersonScope(tools=["publish_post"])})
    gate = Customs(policy=pol)
    assert gate.inspect(mail(actor="ana@acme.example")).decision == Decision.CLEAR
    v = gate.inspect(mail(actor="bo@acme.example"))
    assert v.decision == Decision.DENY and any(f.details.get("rule") == "delegation_scope" for f in v.findings)
    v = gate.inspect(mail(actor="eve@acme.example"))
    assert v.decision == Decision.DENY


def test_tools_can_require_a_named_person():
    gate = Customs(policy=Policy(require_actor=["send_email"]))
    v = gate.inspect(mail())
    assert v.decision == Decision.HOLD and any(f.details.get("rule") == "actor_required" for f in v.findings)
    assert gate.inspect(mail(actor="ana@acme.example")).decision == Decision.CLEAR


def test_delegation_chain_must_end_with_the_acting_agent():
    gate = Customs(policy=Policy())
    v = gate.inspect(mail(actor="ana@acme.example", delegation=["ana@acme.example", "planner"]))
    assert v.decision == Decision.HOLD
    ok = gate.inspect(mail(actor="ana@acme.example", delegation=["ana@acme.example", "gtm-agent"]))
    assert ok.decision == Decision.CLEAR


def test_clearance_names_the_person_hashed_and_verify_checks_it():
    gate = Customs(policy=Policy())
    v = gate.inspect(mail(actor="Ana@Acme.example"))
    claims = signing.verify(v.clearance)["claims"]
    assert claims["actor"] == signing.sha("ana@acme.example") and "acme" not in v.clearance.split(".")[1]
    assert signing.verify(v.clearance, actor="ana@acme.example")["ok"]
    assert not signing.verify(v.clearance, actor="bo@acme.example")["ok"]


def test_the_record_keeps_only_the_persons_fingerprint():
    gate = Customs(policy=Policy())
    gate.inspect(mail(actor="ana@acme.example", delegation=["ana@acme.example", "gtm-agent"]))
    rec = gate.audit.entries(5)[0]["record"]["action"]
    assert rec["actor"].startswith("subj_") and "ana@" not in str(rec)


# --- Gap 2: discovery from traffic ------------------------------------------------------------
def test_inventory_lists_agents_and_flags_unregistered_ones():
    pol = Policy(agents={"gtm-agent": AgentScope(tools=["send_email"], purposes=["cold_outreach"])}, strict_agents=True)
    gate = Customs(policy=pol)
    gate.inspect(mail())
    gate.inspect(mail(agent_id="rogue-bot"))
    inv = inventory(gate)
    names = {a["agent"]: a for a in inv["agents"]}
    assert names["rogue-bot"]["state"] == "unregistered" and inv["unregistered"] == ["rogue-bot"]
    assert names["gtm-agent"]["state"] == "enforced" and names["gtm-agent"]["tools"][0]["tool"] == "send_email"


def test_new_agents_can_be_watched_instead_of_denied():
    pol = Policy(agents={"gtm-agent": AgentScope(tools=["send_email"], purposes=["cold_outreach"])}, strict_agents=True,
                 new_agents="watch")
    gate = Customs(policy=pol)
    v = gate.inspect(mail(agent_id="rogue-bot"))
    assert v.decision == Decision.CLEAR and v.shadow == Decision.DENY
    assert inventory(gate)["agents"][0]["watched"]


def test_discovery_endpoint(client):  # noqa: F811
    ws = new_ws(client)
    client.post(f"/v1/inspect?ws={ws}", json=mail().model_dump(mode="json"))
    d = client.get(f"/v1/discovery?ws={ws}").json()
    assert any(a["agent"] == "gtm-agent" for a in d["agents"])


# --- Gap 3: the second masking tier ---------------------------------------------------------------
def test_context_masking_finds_unlisted_names_addresses_and_birth_dates():
    t = ("Hi Priya,\nShip it to 42 Harbor View Road for Mr. Tom Baker (born on 04/12/1988).\n"
         "My name is Lena and I'm on the team.\nThanks,\nJess Ortega")
    out, tokens = mask(t)
    for v in ("Priya", "42 Harbor View Road", "Tom Baker", "04/12/1988", "Lena", "Jess Ortega"):
        assert v not in out and v in tokens.values()
    assert "I'm on the team" in out  # ordinary words stay


def test_context_masking_leaves_teams_and_companies():
    out, _ = mask("Hi Northwind Freight team,\nHello Team!\nCongrats on the $12M Series A.")
    assert "Northwind Freight" in out and "Hello Team" in out


# --- Gap 4: limits on the whole run ---------------------------------------------------------------
WEB = [Evidence(id="p", url="https://northwind.example/about", kind="web", text="Northwind raised $12M.")]


def test_rule_of_two_holds_a_run_with_untrusted_input_personal_data_and_an_outside_write():
    gate = Customs(policy=Policy())
    assert gate.inspect(mail(run_id="r1", evidence=WEB)).decision == Decision.CLEAR  # web + write: two of three
    gate.sessions.note_read("r1")  # now the run has read a person's data too
    v = gate.inspect(mail(run_id="r1", evidence=WEB, recipient=Recipient(email="sam@northwind.example")))
    assert v.decision == Decision.HOLD and any(f.details.get("rule") == "rule_of_two" for f in v.findings)
    assert gate.inspect(mail(run_id="r2", evidence=WEB)).decision == Decision.CLEAR  # another run is unaffected


def test_run_action_cap():
    gate = Customs(policy=Policy(session=Session(max_actions=2)))
    for i in range(2):
        assert gate.inspect(mail(run_id="r", recipient=Recipient(email=f"p{i}@x.example"))).decision == Decision.CLEAR
    v = gate.inspect(mail(run_id="r", recipient=Recipient(email="p9@x.example")))
    assert v.decision == Decision.HOLD and any(f.details.get("rule") == "session_actions" for f in v.findings)


def test_rule_of_two_through_the_agent(client):  # noqa: F811
    ws = new_ws(client)
    r = client.post(f"/v1/runs?ws={ws}", json={"faults": ["read_then_write"]}).json()["results"][0]
    assert r["decision"] == "hold"
    assert any("Rule of Two" in " ".join(t.get("reasons") or []) for t in r["trace"])


# --- Gap 6: AI Act evidence ---------------------------------------------------------------------------
def test_ai_act_evidence(client):  # noqa: F811
    ws = new_ws(client)
    client.post(f"/v1/inspect?ws={ws}", json=mail().model_dump(mode="json"))
    r = client.get(f"/v1/compliance/ai-act?ws={ws}").json()
    arts = [a["article"] for a in r["articles"]]
    assert arts[:2] == ["Article 12", "Article 14"] and "Article 17 / EN 18286" in arts
    assert "not a conformity assessment" in r["caveat"]
    assert any("not streamed" in g["text"].lower() for g in r["gaps"])  # no audit export set: a stated gap
    md = client.get(f"/v1/compliance/ai-act?ws={ws}&format=md").text
    assert md.startswith("# EU AI Act evidence")
