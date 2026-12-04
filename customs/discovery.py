"""Which agents and tools are actually out there, from the traffic Customs has seen.

A security team turns enforcement on only after it can see what's running. Every action and every read that reaches
Customs names an agent and a tool, so the record already says which agents exist, which tools they call and how
often, and which of them the rules don't know about. Nothing is installed on the agents for this: point them at
Customs (with `new_agents: watch` so unknown ones are watched, not denied) and the inventory fills itself in.
"""

from __future__ import annotations

from collections import defaultdict

SKIP = {"approval", "data_read", "policy_change", "replayed"}


def inventory(gate, limit: int = 5000) -> dict:
    pol = gate.policy
    seen: dict[str, dict] = defaultdict(lambda: {"tools": defaultdict(lambda: {"count": 0, "decisions": defaultdict(int)}),
                                                 "reads": 0, "first": None, "last": None})
    for e in reversed(gate.audit.entries(limit)):  # oldest first
        rec, d = e["record"], e["decision"]
        a = rec.get("action") if isinstance(rec, dict) else None
        if a and a.get("agent_id") and a.get("tool"):
            agent, tool = a["agent_id"], a["tool"]
            t = seen[agent]["tools"][tool]
            t["count"] += 1
            v = (rec.get("verdict") or {})
            t["decisions"][(v.get("shadow") and f"watched ({v['shadow']})") or d] += 1
            at = a.get("created_at")
        elif d == "data_read" and isinstance(rec, dict) and rec.get("agent"):
            agent, at = rec["agent"], rec.get("at")
            seen[agent]["reads"] += 1
        else:
            continue
        s = seen[agent]
        s["first"] = s["first"] or at
        s["last"] = at or s["last"]
    registry = pol.agents or {}
    shadow = set(pol.shadow or [])
    agents = []
    for name, s in seen.items():
        scope = registry.get(name)
        tools = []
        for tool, t in sorted(s["tools"].items(), key=lambda kv: -kv[1]["count"]):
            allowed = None if not registry else bool(scope and tool in scope.tools)
            tools.append({"tool": tool, "count": t["count"], "decisions": dict(t["decisions"]), "allowed": allowed})
        unreg = bool(registry) and scope is None
        watched = "*" in shadow or name in shadow or (unreg and pol.new_agents == "watch")
        state = "unregistered" if unreg else "watched" if watched else "enforced"
        agents.append({"agent": name, "state": state, "watched": watched, "registered": scope is not None or not registry,
                       "tools": tools, "reads": s["reads"], "first_seen": s["first"], "last_seen": s["last"],
                       "unlisted_tools": [t["tool"] for t in tools if t["allowed"] is False]})
    agents.sort(key=lambda a: (a["state"] != "unregistered", not a["unlisted_tools"], a["agent"]))
    quiet = sorted(set(registry) - set(seen) - {"customs-rollback"})
    return {"agents": agents, "registered_but_unseen": quiet, "new_agents": pol.new_agents,
            "unregistered": [a["agent"] for a in agents if a["state"] == "unregistered"],
            "note": "Built from the actions and reads Customs has ruled on; no agent code changes needed."}
