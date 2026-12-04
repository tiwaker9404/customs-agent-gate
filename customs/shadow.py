"""Shadow mode: Customs watches live agents without stopping them, and reports what it would have stopped.

This is how a team trials Customs on agents already in production: turn it on for an agent (or "*"), let it run
for a week, read the report, then switch to enforcing. Every ruling is still made and filed in the audit record;
only the outcome differs: the action goes through, and the verdict carries `shadow`, the ruling it would have had.
"""
from __future__ import annotations

from collections import Counter

from customs.inspectors.money import MONEY_TOOLS

STOPPED = ("deny", "hold", "amend")


def report(gate, limit: int = 2000) -> dict:
    """What shadow mode saw: actions watched, what would have been stopped, by rule and agent, with examples."""
    watched, would, by_rule, by_agent, examples = 0, Counter(), Counter(), Counter(), []
    money = 0.0
    for e in gate.audit.entries(limit=limit):
        rec = e["record"]
        v, a = rec.get("verdict") or {}, rec.get("action") or {}
        if "shadow" not in v or v.get("shadow") is None:
            continue
        watched += 1
        d = v["shadow"]
        if d not in STOPPED:
            continue
        would[d] += 1
        by_agent[a.get("agent_id", "?")] += 1
        rules = [f.get("rule") or f["inspector"] for f in v.get("findings", []) if f["decision"] != "clear"]
        for r in set(rules):
            by_rule[r] += 1
        amount = (a.get("args") or {}).get("amount")
        if a.get("tool") in MONEY_TOOLS and d in ("deny", "hold") and isinstance(amount, (int, float)):
            money += float(amount)
        if len(examples) < 12:
            examples.append({"action_id": e["action_id"], "agent": a.get("agent_id"), "tool": a.get("tool"),
                             "would_have": d, "at": v.get("decided_at"),
                             "reasons": [f["reason"] for f in v.get("findings", []) if f["decision"] != "clear"][:3]})
    return {
        "shadow_agents": list(gate.policy.shadow or []),
        "watched": watched,
        "would_have_stopped": sum(would[d] for d in ("deny", "hold")),
        "would_have": {d: would[d] for d in STOPPED},
        "by_rule": dict(by_rule.most_common()),
        "by_agent": dict(by_agent.most_common()),
        "money_it_would_have_held": round(money, 2),
        "examples": examples,
    }
