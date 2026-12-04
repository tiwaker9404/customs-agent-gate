import time

from customs.gateway import Customs
from customs.models import Decision, Finding

GOOD = "Hi Dana, congrats on the $12M Series A. Saw you're hiring 4 dispatch engineers."


def test_clean_action_clears_and_counts_send(gate, make_action):
    v = gate.inspect(make_action(GOOD))
    assert v.decision == Decision.CLEAR, v.reasons
    assert gate.crm.sends_today("agent") == 1


def test_most_severe_finding_wins(gate, make_action):
    v = gate.inspect(make_action("Congrats on your $40M Series B. SSN 123-45-6789"))
    assert v.decision == Decision.DENY
    assert {f.inspector for f in v.findings if f.decision != Decision.CLEAR} >= {"claims", "pii"}


class Boom:
    name = "boom"

    def inspect(self, action, ctx):
        raise RuntimeError("bug")


class Slow:
    name = "slow"

    def inspect(self, action, ctx):
        time.sleep(1)
        return [Finding(inspector="slow", decision=Decision.CLEAR, reason="ok")]


def test_inspector_error_fails_closed(policy, crm, make_action):
    v = Customs(policy=policy, crm=crm, inspectors=[Boom()]).inspect(make_action(GOOD))
    assert v.decision == Decision.HOLD and "failing closed" in v.findings[0].reason


def test_inspector_timeout_fails_closed(policy, crm, make_action):
    policy.inspector_timeout_s = 0.05
    v = Customs(policy=policy, crm=crm, inspectors=[Slow()]).inspect(make_action(GOOD))
    assert v.decision == Decision.HOLD and "timed out" in v.findings[0].reason


def test_idempotency_key_returns_same_verdict(gate, make_action):
    a = make_action(GOOD, idempotency_key="k1")
    v1, v2 = gate.inspect(a), gate.inspect(a)
    assert v2.replayed and v2.action_id == v1.action_id and v2.decision == v1.decision
    assert gate.crm.sends_today("agent") == 1


def test_ruling_survives_a_restart_and_remembers_it_ran(gate, make_action):
    a = make_action(GOOD, idempotency_key="k2")
    v1 = gate.inspect(a)
    gate.mark_ran(v1.action_id)
    restarted = Customs(policy=gate.policy, crm=gate.crm, audit=gate.audit)  # a fresh process, same database
    v2 = restarted.inspect(make_action(GOOD, idempotency_key="k2"))
    assert v2.replayed and v2.already_ran and v2.action_id == v1.action_id
    assert gate.audit.verify()[0]


def test_audit_chain_detects_tampering(gate, make_action):
    gate.inspect(make_action(GOOD))
    gate.inspect(make_action("Congrats on your $40M Series B."))
    assert gate.audit.verify() == (True, None)
    from sqlalchemy import update
    from customs import db
    with gate.audit.engine.begin() as c:
        c.execute(update(db.audit).where(db.audit.c.seq == 2).values(decision="clear", payload="{}"))
    assert gate.audit.verify() == (False, 2)
