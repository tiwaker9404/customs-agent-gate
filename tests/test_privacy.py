from customs.models import Decision
from customs.policy import AgentScope
from customs.privacy import subject_id
from customs.store import Store

GOOD = "Hi Dana, congrats on the $12M Series A. Saw you're hiring 4 dispatch engineers."


def test_unregistered_agent_and_out_of_scope_tool_are_denied(gate, make_action):
    gate.policy.agents = {"sdr-bot": AgentScope(tools=["send_email"], purposes=["cold_outreach"])}
    assert gate.inspect(make_action(GOOD, agent_id="rogue")).decision == Decision.DENY
    assert gate.inspect(make_action(GOOD, agent_id="sdr-bot", tool="crm_upsert")).decision == Decision.DENY
    assert gate.inspect(make_action(GOOD, agent_id="sdr-bot", purpose="marketing")).decision == Decision.DENY
    assert gate.inspect(make_action(GOOD, agent_id="sdr-bot")).decision == Decision.CLEAR


def test_audit_chain_holds_no_personal_data(gate, make_action):
    gate.inspect(make_action(GOOD))
    raw = gate.audit.entries(1)[0]["record"].__repr__()
    assert "dana@northwind.example" not in raw and "Dana Reyes" not in raw and "Series A" not in raw
    assert subject_id("dana@northwind.example") in raw


def test_erasure_deletes_everywhere_and_keeps_chain_verifiable(gate, make_action):
    store = Store()
    store.deliver("run1", "a1", "send_email", {"recipient": {"email": "dana@northwind.example"}, "body": "x"})
    gate.inspect(make_action(GOOD))
    report = gate.erase("Dana@Northwind.example", store)
    assert report["vault_rows_deleted"] == 1 and report["crm_record_deleted"] and report["deliveries_deleted"] == 1
    assert report["audit_chain_intact"] and gate.audit.verify() == (True, None)
    assert gate.audit.vault_get(subject_id("dana@northwind.example")) == []
    v = gate.inspect(make_action(GOOD))
    assert v.decision == Decision.DENY and any(f.details.get("rule") == "erasure" for f in v.findings)
