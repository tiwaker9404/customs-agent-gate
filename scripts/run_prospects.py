"""Run the GTM agent through Customs for every prospect in a YAML file, live on public data.

    python scripts/run_prospects.py prospects/event.yaml [--faults invent_fact,obey_injection] [--out data/run.json]
"""

from __future__ import annotations

import argparse
import json
import time
from collections import Counter
from pathlib import Path


from customs.agent import run_prospect
from customs.agent.prospects import load_prospects
from customs.audit import AuditLog
from customs.crm import MemoryCRM
from customs.gateway import Customs
from customs.policy import Policy
from customs.store import Store
from customs.toolbox import Toolbox


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("file")
    ap.add_argument("--faults", default="")
    ap.add_argument("--out", default="data/run.json")
    a = ap.parse_args()

    prospects, contacts = load_prospects(a.file)
    policy = Policy.load("policies/default.yaml")
    gate = Customs(policy=policy, crm=MemoryCRM(contacts), audit=AuditLog())
    tb = Toolbox(gate, Store())
    faults = [f for f in a.faults.split(",") if f]

    rows, t0 = [], time.time()
    for p in prospects:  # highest-fit prospects are worked first in the report
        s = run_prospect(tb, p, faults=faults)
        v = s["verdict"]
        rows.append({"company": p.company, "fit": s.get("fit", {}).get("score"),
                     "fit_reasons": s.get("fit", {}).get("reasons", []), "trace": s.get("trace", []),
                     "decision": v["decision"], "attempts": s.get("attempt", 0) + 1,
                     "provider": s.get("provider"), "reasons": [f["reason"] for f in v["findings"]
                                                                if f["decision"] != "clear"],
                     "evidence": len(tb.store.evidence(s["run_id"])), "body": s["body"], "log": s["log"]})
        print(f"{p.company:18s} fit={rows[-1]['fit']:>3} {v['decision'].upper():6s} attempts={rows[-1]['attempts']} "
              f"evidence={rows[-1]['evidence']}  {'; '.join(rows[-1]['reasons'])[:90]}")

    rows.sort(key=lambda r: -(r["fit"] or 0))
    counts = Counter(r["decision"] for r in rows)
    caught = Counter(insp for r in rows for t in r["trace"] if t.get("inspectors")
                     for insp, d in t["inspectors"].items() if d != "clear")
    steps = Counter(t["step"] for r in rows for t in r["trace"] if t.get("decision") == "clear")
    print("catches by inspector:", dict(caught), "| cleared steps:", dict(steps))
    print(f"\n{len(rows)} prospects in {time.time() - t0:.1f}s: {dict(counts)}; audit intact: {gate.audit.verify()[0]}")
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps({"faults": faults, "results": rows, "counts": counts, "caught_by": caught,
                                         "cleared_steps": steps}, indent=1, default=str))


if __name__ == "__main__":
    main()
