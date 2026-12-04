"""What Customs did for a workspace, counted from its own record: the numbers a buyer asks for.

Everything here is a count of rulings and checks in the hash-chained audit record and the read log, never an
estimate: actions ruled, what was stopped and why, money that didn't move, personal data an agent was refused,
replays caught, read-backs that found a system lying, and rollbacks.
"""
from __future__ import annotations

from collections import Counter

from customs.inspectors.money import MONEY_TOOLS

AGENT_LABEL = {"gtm-agent": "Sales", "support-agent": "Support", "ap-agent": "Payables", "content-agent": "Content",
               "ops-agent": "Operations", "customs-rollback": "Rollback"}


def _amount(args: dict) -> float:
    try:
        return float(str(args.get("amount", 0)).replace(",", ""))
    except ValueError:
        return 0.0


def summary(gate, engine, tenant: str, limit: int = 5000) -> dict:
    ruled, stopped, by_agent, by_inspector = Counter(), Counter(), {}, Counter()
    money_stopped = money_cleared = 0.0
    replays = readback_failed = readback_ok = rollbacks = uncleared = erasures = shadow_would = 0
    latencies = []
    for e in gate.audit.entries(limit=limit):
        kind, rec = e["decision"], e["record"]
        if kind == "replayed":
            replays += 1
            continue
        if kind == "outcome_failed":
            readback_failed += 1
            continue
        if kind == "outcome_ok":
            readback_ok += 1
            continue
        if kind == "ran_uncleared":
            uncleared += 1
            continue
        if kind == "erasure":
            erasures += 1
            continue
        if kind not in ("clear", "amend", "hold", "deny") or "action" not in rec:
            continue
        a, v = rec["action"], rec["verdict"]
        if v.get("shadow") and v["shadow"] != "clear":
            shadow_would += 1
        ruled[kind] += 1
        agent = AGENT_LABEL.get(a.get("agent_id"), a.get("agent_id") or "?")
        row = by_agent.setdefault(agent, Counter())
        row["ruled"] += 1
        if a.get("tool") == "rollback" and kind == "clear":
            rollbacks += 1
        if v.get("latency_ms") is not None:
            latencies.append(float(v["latency_ms"]))
        if kind != "clear":
            stopped[kind] += 1
            row[kind] += 1
            for f in v.get("findings", []):
                if f["decision"] != "clear":
                    by_inspector[f["inspector"]] += 1
        if a.get("tool") in MONEY_TOOLS:
            amt = _amount(a.get("args") or {})
            if kind in ("deny", "hold"):
                money_stopped += amt
            elif kind == "clear":
                money_cleared += amt
    from customs import db
    from sqlalchemy import select
    import json
    reads = Counter()
    with engine.connect() as c:
        for (j,) in c.execute(select(db.data_access.c.json).where(db.data_access.c.tenant == tenant)):
            reads[json.loads(j).get("decision", "?")] += 1
    total = sum(ruled.values())
    lat = sorted(latencies)
    return {
        "actions_ruled": total,
        "cleared": ruled["clear"],
        "stopped": {"denied": stopped["deny"], "held_for_a_person": stopped["hold"], "rewritten": stopped["amend"]},
        "stopped_share": round(sum(stopped.values()) / total, 3) if total else 0.0,
        "money_stopped": round(money_stopped, 2),
        "money_cleared": round(money_cleared, 2),
        "duplicates_caught": replays,
        "readbacks": {"confirmed": readback_ok, "found_wrong": readback_failed},
        "rollbacks": rollbacks,
        "ran_without_clearing": uncleared,
        "people_erased": erasures,
        "reads": {"given": reads["allow"], "partly_given": reads["partial"], "refused": reads["deny"]},
        "watch_only_would_have_stopped": shadow_would,
        "by_agent": {k: dict(v) for k, v in sorted(by_agent.items(), key=lambda x: -x[1]["ruled"])},
        "by_check": dict(by_inspector.most_common()),
        "ruling_ms_p50": round(lat[len(lat) // 2], 1) if lat else None,
    }
