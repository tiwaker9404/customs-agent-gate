"""Process mining over the audit record: every path the workspace's agents took, and where Customs stopped them.

Each run is a sequence of filed actions (email draft, rewrite, CRM write, correction, follow-ups) and each
has a ruling. Counting those paths across all runs shows where agents fail most, which a single run can't.
"""
from __future__ import annotations

from collections import Counter, defaultdict

STAGES = [
    ("email_0", "Email, first draft"),
    ("email_1", "Email, rewrite"),
    ("crm_0", "CRM write"),
    ("crm_1", "CRM write, corrected"),
    ("seq_0", "Follow-ups"),
    ("readback", "Read back"),
]
_STAGE_OF = {("send_email", 0): "email_0", ("send_email", 1): "email_1", ("crm_upsert", 0): "crm_0",
             ("crm_upsert", 1): "crm_1", ("enroll_sequence", 0): "seq_0"}
_DECISIONS = {"clear", "amend", "hold", "deny"}


def build(entries: list[dict]) -> dict:
    runs: dict[str, list[tuple[int, str, str]]] = defaultdict(list)
    for e in entries:
        rec = e.get("record") or {}
        d = e["decision"]
        if d in _DECISIONS and "action" in rec:
            a = rec["action"]
            rid = a.get("run_id")
            stage = _STAGE_OF.get((a.get("tool"), min(int(a.get("attempt") or 0), 1)))
            if rid and stage:
                runs[rid].append((e["seq"], stage, d))
        elif d in ("outcome_ok", "outcome_failed") and rec.get("run_id"):
            runs[rec["run_id"]].append((e["seq"], "readback", "ok" if d == "outcome_ok" else "failed"))

    nodes: Counter = Counter()
    edges: Counter = Counter()
    paths: Counter = Counter()
    ends: Counter = Counter()
    for steps in runs.values():
        steps.sort()
        seq = [f"{stage}:{dec}" for _, stage, dec in steps]
        prev = "start"
        for node in seq:
            nodes[node] += 1
            edges[(prev, node)] += 1
            prev = node
        ends[prev] += 1
        paths[" > ".join(seq)] += 1

    def label(node: str) -> str:
        stage, dec = node.split(":")
        return {"clear": "cleared", "amend": "sent back", "hold": "held", "deny": "denied",
                "ok": "all confirmed", "failed": "a check failed"}[dec]

    return {
        "runs": len(runs),
        "stages": [{"id": sid, "label": lab} for sid, lab in STAGES],
        "nodes": [{"id": n, "stage": n.split(":")[0], "decision": n.split(":")[1], "label": label(n), "count": c}
                  for n, c in nodes.items()],
        "edges": [{"from": a, "to": b, "count": c} for (a, b), c in edges.items()],
        "paths": [{"path": p, "count": c} for p, c in paths.most_common(6)],
        "summary": _summary(runs),
    }


def _summary(runs: dict) -> dict:
    first_try = rewritten = stopped = readback_failed = crm_fixed = 0
    for steps in runs.values():
        got = {(stage, dec) for _, stage, dec in steps}
        emails = [dec for _, stage, dec in steps if stage.startswith("email")]
        if emails and emails[-1] != "clear":
            stopped += 1
        elif emails and len(emails) == 1:
            first_try += 1
        elif emails:
            rewritten += 1
        if ("crm_1", "clear") in got:
            crm_fixed += 1
        if ("readback", "failed") in got:
            readback_failed += 1
    total = first_try + rewritten + stopped
    pct = lambda num, den: round((num / den) * 100, 1) if den else 0.0  # noqa: E731
    return {
        "cleared_first_try": first_try,
        "cleared_after_rewrite": rewritten,
        "stopped": stopped,
        "crm_write_corrected": crm_fixed,
        "readback_failed": readback_failed,
        "first_try_clear_pct": pct(first_try, total),
        "rewrite_recovery_pct": pct(rewritten, rewritten + stopped),
        "stop_rate_pct": pct(stopped, total),
        "readback_catch_pct": pct(readback_failed, len(runs)),
    }
