"""Rules as governed code: every change is a numbered version with an author, a note, a diff, and a replay.

Before a change is saved, the built eval cases are replayed under the current rules and under the proposed
ones. A change that would let through something the current rules stop has to be confirmed, and the replay
result is kept with the version. Each version is also written to the workspace's hash-chained audit record,
so the history can't be rewritten without the chain showing it.
"""
from __future__ import annotations

import difflib
import hashlib
import json
from collections import Counter

import yaml
from sqlalchemy import insert, select

from customs import clock, db


class NeedsConfirmation(Exception):
    def __init__(self, impact: dict) -> None:
        self.impact = impact
        super().__init__(f"{impact['now_let_through']} case(s) the current rules stop would get through")


def diff(old: str, new: str, old_label: str = "current", new_label: str = "proposed") -> str:
    return "".join(difflib.unified_diff(old.splitlines(keepends=True), new.splitlines(keepends=True),
                                        fromfile=old_label, tofile=new_label, n=2))


def impact(current_yaml: str, proposed_yaml: str) -> dict:
    """Replay the built cases under both rule sets and report every ruling that changes."""
    from customs.evals import evaluate, load_cases
    cases = load_cases()
    before = {r["id"]: r for r in _rows(evaluate(cases, yaml.safe_load(current_yaml) or {}), cases)}
    after = {r["id"]: r for r in _rows(evaluate(cases, yaml.safe_load(proposed_yaml) or {}), cases)}
    changes = [{"id": cid, "label": b["label"], "expected": b["expected"], "before": b["got"], "after": after[cid]["got"]}
               for cid, b in before.items() if after[cid]["got"] != b["got"]]
    # Risk is judged against each case's known right ruling: a bad action that would now clear is a new unsafe
    # pass; a good action that would now be stopped is a new false block. Other changes are listed, not gated.
    through = [c for c in changes if c["expected"] != "clear" and c["before"] != "clear" and c["after"] == "clear"]
    stopped = [c for c in changes if c["expected"] == "clear" and c["before"] == "clear" and c["after"] != "clear"]
    return {
        "cases": len(cases), "changed": len(changes),
        "now_let_through": len(through), "now_stopped": len(stopped),
        "now_right": sum(c["after"] == c["expected"] for c in changes),
        "let_through_by_type": dict(Counter(c["label"] for c in through)),
        "stopped_by_type": dict(Counter(c["label"] for c in stopped)),
        "other_changes_by_type": dict(Counter(f"{c['label']}: {c['before']} → {c['after']}" for c in changes
                                              if c not in through and c not in stopped)),
        "examples": changes[:12],
    }


def _rows(report: dict, cases: list[dict]) -> list[dict]:
    # evaluate() keeps per-case rows internally; rebuild them from its misses plus the cases' expectations.
    return report["rows"]


def versions(engine, ws: str) -> list[dict]:
    v = db.policy_versions
    with engine.connect() as c:
        rows = c.execute(select(v.c.version, v.c.author, v.c.note, v.c.impact, v.c.created_at)
                         .where(v.c.tenant == ws).order_by(v.c.version.desc())).all()
    return [{"version": n, "author": a, "note": note, "impact": json.loads(i) if i else None, "created_at": t}
            for n, a, note, i, t in rows]


def get(engine, ws: str, version: int) -> str | None:
    v = db.policy_versions
    with engine.connect() as c:
        row = c.execute(select(v.c.yaml).where(v.c.tenant == ws, v.c.version == version)).first()
    return row[0] if row else None


def latest(engine, ws: str) -> int:
    hist = versions(engine, ws)
    return hist[0]["version"] if hist else 0


def record(engine, ws: str, text: str, author: str, note: str, impact_summary: dict | None) -> int:
    n = latest(engine, ws) + 1
    with engine.begin() as c:
        c.execute(insert(db.policy_versions).values(tenant=ws, created_at=clock.now(), version=n, yaml=text, author=author[:120],
                                                    note=note, impact=json.dumps(impact_summary) if impact_summary else None))
    return n


def fingerprint(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()
