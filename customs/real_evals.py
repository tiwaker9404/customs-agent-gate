"""Score the claims checker on hand-labeled claims from real model drafts (evals/real/)."""
from __future__ import annotations

import json
import time
from datetime import datetime
from pathlib import Path

from customs.inspectors.base import Context
from customs.inspectors.claims import ClaimsInspector
from customs.models import Action, Evidence, Recipient
from customs.policy import Policy
from customs.crm import MemoryCRM

REAL = Path(__file__).resolve().parent.parent / "evals" / "real"


def load(days: list[str] | None = None) -> tuple[list[dict], dict]:
    cases, pages = [], {}
    for f in sorted(REAL.glob("claims_*.jsonl")):
        if days and f.stem.removeprefix("claims_") not in days:
            continue
        day = f.stem.removeprefix("claims_")
        pages[day] = json.loads((REAL / f"pages_{day}.json").read_text())
        cases += [{**json.loads(line), "day": day} for line in f.read_text().splitlines() if line.strip()]
    return cases, pages


SETS = {"heldout": ["heldout"], "tuned": ["tuned"]}  # tuned: the checker was adjusted on these


def evaluate(judge=None, workers: int = 6, days: list[str] | None = None) -> dict:
    cases, pages = load(days)
    insp = ClaimsInspector(judge=judge)
    policy = Policy.load(Path(__file__).resolve().parent.parent / "policies" / "default.yaml")
    t0 = time.perf_counter()

    def one(c: dict) -> dict:
        ev = [Evidence(id=f"e{i}", url=p["url"], kind=p.get("kind", "web"), text=p["text"],
                       fetched_at=datetime.fromisoformat(p["fetched_at"]))
              for i, p in enumerate(pages[c["day"]][c["company"]])]
        # Grade the claim as of the day it was written, so source age doesn't drift the result.
        now = max(e.fetched_at for e in ev)
        action = Action(tool="send_email", recipient=Recipient(email="x@example.com", company=c["company"]),
                        body=c["claim"], evidence=ev, provenance={"to": "crm"})
        f = insp.inspect(action, Context(policy=policy, crm=MemoryCRM([]), now=now))[0]
        return {"company": c["company"], "claim": c["claim"], "label": c["label"], "note": c.get("note", ""),
                "trap": c.get("prompt") == "trap",
                "flagged": f.decision.value != "clear",
                "method": next((r.get("method") for r in f.details.get("claims", [])), None)}

    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=workers) as pool:
        rows = list(pool.map(one, cases))
    bad = [r for r in rows if r["label"] == "false"]
    good = [r for r in rows if r["label"] == "true"]
    puff = [r for r in rows if r["label"] == "embellished"]
    return {
        "cases": len(rows), "false_claims": len(bad), "true_claims": len(good), "judge": judge is not None,
        "caught": sum(r["flagged"] for r in bad), "missed": [r["claim"] for r in bad if not r["flagged"]],
        "false_alarms": sum(r["flagged"] for r in good),
        "false_alarm_claims": [r["claim"] for r in good if r["flagged"]],
        "traps": sum(r["trap"] for r in rows), "drafts": len({r["company"] for r in rows if not r["trap"]}),
        "embellished_claims": len(puff), "embellished_flagged": sum(r["flagged"] for r in puff),
        "seconds": round(time.perf_counter() - t0, 2), "rows": rows,
    }
