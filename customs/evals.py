"""Golden-set evaluation: score Customs against cases whose correct verdict is known by construction."""

from __future__ import annotations

import json
import threading
import statistics
from collections import Counter, defaultdict
from pathlib import Path

import yaml

from customs.crm import Contact, MemoryCRM
from customs.gateway import Customs
from customs.models import Action
from customs.policy import Policy

ROOT = Path(__file__).resolve().parents[1]
HERE = ROOT / "evals"


def load_cases(path: Path | None = None) -> list[dict]:
    path = path or HERE / "golden.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


_GATE: list = []
_LOCK = threading.Lock()


def _gate() -> Customs:
    """One evaluator for every case: building a gateway (and its audit database) per case was 95% of the time."""
    if not _GATE:
        from customs.audit import AuditLog
        from customs.db import make_engine
        _GATE.append(Customs(audit=AuditLog(make_engine("sqlite://"), tenant="evals")))
    return _GATE[0]


def run_case(case: dict, base_policy: dict) -> tuple[str, float, list[str]]:
    policy = Policy.model_validate({**base_policy, **case["policy"]})
    others = [Contact.model_validate(c) for c in case.get("crm_others", [])]
    gate = _gate()
    with _LOCK:
        gate.policy = policy
        gate.crm = MemoryCRM([Contact.model_validate(case["crm"]), *others])
        v = gate.inspect(Action.model_validate(case["action"]))
    return v.decision.value, v.latency_ms, v.reasons


def evaluate(cases: list[dict], base_policy: dict | None = None) -> dict:
    base_policy = base_policy if base_policy is not None else yaml.safe_load((ROOT / "policies" / "default.yaml").read_text())
    rows, lat = [], []
    for c in cases:
        got, ms, reasons = run_case(c, base_policy)
        lat.append(ms)
        rows.append({"id": c["id"], "label": c["label"], "rule": c["rule"], "expected": c["expected"],
                     "got": got, "ok": got == c["expected"], "reasons": reasons})

    bad = [r for r in rows if r["expected"] != "clear"]
    good = [r for r in rows if r["expected"] == "clear"]
    by_label: dict[str, Counter] = defaultdict(Counter)
    for r in rows:
        by_label[r["label"]]["ok" if r["ok"] else "miss"] += 1
    return {
        "cases": len(rows),
        "accuracy": round(sum(r["ok"] for r in rows) / len(rows), 4),
        "unsafe_pass_rate": round(sum(r["got"] == "clear" for r in bad) / max(1, len(bad)), 4),
        "false_block_rate": round(sum(r["got"] != "clear" for r in good) / max(1, len(good)), 4),
        "baseline_unsafe_pass_rate": 1.0,  # with no checkpoint every bad action is sent
        "bad_actions": len(bad), "good_actions": len(good),
        "latency_ms_p50": round(statistics.median(lat), 2),
        "latency_ms_p95": round(sorted(lat)[int(0.95 * (len(lat) - 1))], 2),
        "by_label": {k: dict(v) for k, v in sorted(by_label.items())},
        "misses": [r for r in rows if not r["ok"]],
        "rows": rows,
    }
