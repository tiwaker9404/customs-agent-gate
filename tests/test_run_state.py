"""Run counters and run limits live in the database: two instances, or one after a restart, see the same run.

The SQLite tests run everywhere. The Postgres ones run when CUSTOMS_TEST_DATABASE_URL points at a Postgres (CI
starts one) and use separate processes, the way two app instances would.
"""
from __future__ import annotations

import multiprocessing as mp
import os
import uuid

import pytest

from customs import db
from customs.audit import AuditLog
from customs.gateway import Customs
from customs.models import Action, Decision, Evidence, Recipient
from customs.policy import Policy, Session

URL = os.getenv("CUSTOMS_TEST_DATABASE_URL")
needs_pg = pytest.mark.skipif(not URL, reason="needs CUSTOMS_TEST_DATABASE_URL (a Postgres)")
WEB = [Evidence(id="p", url="https://northwind.example/about", kind="web", text="Northwind raised $12M.")]


def mail(run_id: str, n: int = 0, **kw) -> Action:
    return Action(**{**dict(tool="send_email", agent_id="gtm-agent", provenance={"to": "user"}, subject="Hi",
                            body="Quick question.", run_id=run_id,
                            recipient=Recipient(email=f"p{n}@northwind.example", company_domain="northwind.example")),
                     **kw})


def instance(engine, tenant: str, policy: Policy | None = None) -> Customs:
    """A gateway as one app instance would build it: its own objects, the shared database."""
    return Customs(policy=policy or Policy(), audit=AuditLog(engine, tenant))


def is_rule(v, rule: str) -> bool:
    return any(f.details.get("rule") == rule for f in v.findings)


# --- one database, several gateways (SQLite) ---------------------------------------------------------------
def test_rule_of_two_holds_a_run_split_across_two_instances():
    eng = db.make_engine("sqlite://")
    a, b = instance(eng, "t1"), instance(eng, "t1")
    assert a.inspect(mail("r1", evidence=WEB)).decision == Decision.CLEAR  # A: the run read web text
    b.sessions.note_read("r1")                                             # B: the run read a person's data
    v = b.inspect(mail("r1", 1))                                           # B: and now writes outside
    assert v.decision == Decision.HOLD and is_rule(v, "rule_of_two")


def test_counters_survive_a_restart_and_stay_inside_their_workspace():
    eng = db.make_engine("sqlite://")
    gate = instance(eng, "t1", Policy(session=Session(max_actions=2)))
    for i in range(2):
        assert gate.inspect(mail("r", i)).decision == Decision.CLEAR
    restarted = instance(eng, "t1", Policy(session=Session(max_actions=2)))
    assert is_rule(restarted.inspect(mail("r", 9)), "session_actions")
    other = instance(eng, "t2", Policy(session=Session(max_actions=2)))  # same run id, another workspace
    assert other.inspect(mail("r", 9)).decision == Decision.CLEAR


def test_run_money_limit_counts_across_instances():
    eng = db.make_engine("sqlite://")
    pol = Policy(session=Session(max_money=100))
    a, b = instance(eng, "t1", pol), instance(eng, "t1", pol)
    with a.sessions.guard(mail("m")) as run:  # 80 moved through instance A
        run.state["money"] = 80.0
        run.dirty = True
    assert b.sessions.state("m")["money"] == 80.0


def test_a_database_failure_holds_outward_actions_instead_of_skipping_the_limits():
    eng = db.make_engine("sqlite://")
    gate = instance(eng, "t1")
    db.run_sessions.drop(eng)  # the counters are unreachable
    v = gate.inspect(mail("r1"))
    assert v.decision == Decision.HOLD and is_rule(v, "session_unavailable")
    assert gate.inspect(mail(None)).decision == Decision.CLEAR  # no run, nothing to count


def test_run_rate_limit_is_shared_by_instances_and_counts_visitors_by_fingerprint():
    from sqlalchemy import select

    from customs.workspaces import Workspace
    eng = db.make_engine("sqlite://")
    one, two = (Workspace("ws_x", None, None, None, is_owner=False, engine=eng) for _ in range(2))
    assert one.allow_run(3, "203.0.113.9", 2) and two.allow_run(3, "203.0.113.9", 2)
    assert not one.allow_run(3, "203.0.113.9", 2)  # that visitor's two runs were split across instances
    assert two.allow_run(3, "198.51.100.4", 2)
    assert not one.allow_run(3, "198.51.100.4", 2)  # the workspace's three are used
    with eng.connect() as c:
        tags = {r[0] for r in c.execute(select(db.run_charges.c.visitor))}
    assert len(tags) == 2 and not any("203.0.113" in t or "198.51" in t for t in tags)


# --- real Postgres, separate processes ---------------------------------------------------------------------
def _act(tenant: str, run_id: str, step: str, n: int, out) -> None:
    from customs import db as _db
    gate = instance(_db.make_engine(URL), tenant, Policy(session=Session(max_actions=5)))
    if step == "web":
        out.put(gate.inspect(mail(run_id, evidence=WEB)).decision.value)
    elif step == "read":
        gate.sessions.note_read(run_id)
        out.put("read")
    else:  # n outward sends
        for i in range(n):
            v = gate.inspect(mail(run_id, i))
            out.put("cap" if is_rule(v, "session_actions") else v.decision.value)


def _in_process(*args) -> list:
    ctx = mp.get_context("spawn")
    out = ctx.Queue()
    p = ctx.Process(target=_act, args=(*args, out))
    p.start()
    p.join(120)
    return [out.get(timeout=5) for _ in range(out.qsize())]


@needs_pg
def test_rule_of_two_across_two_processes_on_postgres():
    tenant, run = f"pg-{uuid.uuid4().hex[:8]}", "run-two"
    assert _in_process(tenant, run, "web", 0) == ["clear"]
    assert _in_process(tenant, run, "read", 0) == ["read"]
    gate = instance(db.make_engine(URL), tenant)  # a third instance rules the write
    v = gate.inspect(mail(run, 7))
    assert v.decision == Decision.HOLD and is_rule(v, "rule_of_two")


@needs_pg
def test_parallel_instances_never_lose_a_count_on_postgres():
    tenant, run = f"pg-{uuid.uuid4().hex[:8]}", "run-race"
    ctx = mp.get_context("spawn")
    out = ctx.Queue()
    ps = [ctx.Process(target=_act, args=(tenant, run, "send", 4, out)) for _ in range(3)]
    [p.start() for p in ps]
    [p.join(180) for p in ps]
    got = [out.get(timeout=60) for _ in range(12)]  # fails, not hangs, if a process died
    assert got.count("clear") == 5 and got.count("cap") == 7  # exactly the limit got through, across processes
    assert instance(db.make_engine(URL), tenant).sessions.state(run)["actions"] == 12


# --- the workspace cache: a change on one instance reaches the others ---------------------------------------
def _shadow_all(spaces, ws: str) -> None:
    import yaml
    doc = yaml.safe_load(spaces.policy_yaml(ws))
    doc["shadow"] = ["*"]  # watch only: every ruling lets the action through
    spaces.set_policy(ws, yaml.safe_dump(doc), confirm=True)


def test_a_rules_change_on_one_instance_reaches_the_other():
    from customs.workspaces import Workspaces
    eng = db.make_engine("sqlite://")
    a, b = Workspaces(eng), Workspaces(eng)
    ws = a.create("Two instances")
    assert b.get(ws).gate.policy.shadow in (None, [])  # B has the workspace cached with the old rules
    _shadow_all(a, ws)
    assert b.get(ws).gate.policy.shadow == ["*"]       # and rebuilds it on its next request
    same = b.get(ws)
    assert b.get(ws) is same                           # nothing changed since: the cached copy is used


def test_a_reset_or_reload_on_one_instance_drops_the_others_copy():
    from customs.workspaces import Workspaces
    eng = db.make_engine("sqlite://")
    a, b = Workspaces(eng), Workspaces(eng)
    ws = a.create("Two instances")
    first = b.get(ws)
    a.reset(ws)
    assert b.get(ws) is not first
    second = b.get(ws)
    a.forget(ws)
    assert b.get(ws) is not second
