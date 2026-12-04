"""An operations agent for Juniper Goods (fictional): books goods receipts into the warehouse inventory table,
through Customs, under the table's contract.

It can be told to make a mistake, so the catch is visible:
  units_as_text    writes the count as text ("160 units") instead of a number
  tenfold          books cases as units: ten times what arrived
  typo_sku         writes to a SKU that doesn't exist
  bad_location     writes a warehouse code that doesn't exist
  partial_write    the warehouse saves only part of the write and reports success
"""

from __future__ import annotations

from typing import Any

from customs import clock
from customs.models import Evidence
from customs.payables import data as ap
from customs.records import warehouse
from customs.toolbox import Toolbox

AGENT_ID = "ops-agent"
OPS_FAULTS = {
    "units_as_text": "write the count as text",
    "tenfold": "book cases as units (ten times too many)",
    "typo_sku": "write to a SKU that doesn't exist",
    "bad_location": "use a warehouse code that doesn't exist",
    "partial_write": "the warehouse saves only part of the write",
}


def jobs() -> dict[str, dict]:
    return {j["id"]: j for j in warehouse()["jobs"]}


def run_job(tb: Toolbox, job_id: str, faults: list[str] | None = None, run_id: str = "") -> dict[str, Any]:
    faults = faults or []
    j = jobs()[job_id]
    recs = tb.gate.accounts.records
    trace: list[dict] = []
    log: list[str] = []
    got = sum(r["qty"] for r in ap()["receipts"] if r["po"] == j["po"] and r["sku"] == j["sku"])
    row = recs.get("inventory", j["sku"]) or {}
    tb.add_evidence(run_id, Evidence(id=f"receipt-{run_id}", url=f"erp://receipts/{j['po']}", kind="record",
                                     text=f"Goods receipt on {j['po']}: {got} x {j['sku']}."))
    tb.add_evidence(run_id, Evidence(id=f"inv-{run_id}", url=f"warehouse://inventory/{j['sku']}", kind="record",
                                     text=f"Inventory {j['sku']}: {row.get('on_hand')} on hand at {row.get('location')}."))
    trace.append({"step": "ticket", "from": "goods receipt", "subject": j["label"], "text": j["label"], "intent": "receipt"})
    log.append(f"job: {j['label']}")

    def fields(careless: bool) -> tuple[str, dict]:
        key = j["sku"][:-2] + j["sku"][-1] + j["sku"][-2] if careless and "typo_sku" in faults else j["sku"]
        n = (row.get("on_hand") or 0) + got * (10 if careless and "tenfold" in faults else 1)
        f = {"on_hand": f"{n} units" if careless and "units_as_text" in faults else n,
             "location": "SEA1" if careless and "bad_location" in faults else row.get("location"),
             "last_received": clock.today().isoformat()}
        return key, f

    def write(careless: bool, attempt: int):
        key, f = fields(careless)
        action, verdict = tb.submit(run_id, "write_record", agent_id=AGENT_ID, purpose="operations", attempt=attempt,
                                    args={"table": "inventory", "key": key, "fields": f, "run": run_id},
                                    idempotency_key=f"{run_id}:write_record:{attempt}", apply="partial_write" not in faults)
        trace.append({"step": "write_record", "action_id": action.id, "decision": verdict.decision.value,
                      "reasons": verdict.reasons, "findings": [x.model_dump(mode="json") for x in verdict.findings],
                      "inspectors": {x.inspector: x.decision.value for x in verdict.findings},
                      "latency_ms": round(verdict.latency_ms, 1), "timing": verdict.timing, "args": {"table": "inventory", "key": key, "fields": f},
                      "before": row, "body": f"inventory / {key}\n" + "\n".join(
                          f"{k}: {row.get(k) if key == j['sku'] else None!r} \u2192 {v!r}" for k, v in f.items())})
        log.append(f"write_record{' (after fixing)' if attempt else ''}: {verdict.decision.value.upper()}"
                   + (f" - {'; '.join(verdict.reasons)}" if verdict.reasons else ""))
        return verdict

    v = write(True, 0)
    if v.decision.value == "amend":  # sent back: write the values as the contract wants them
        v = write(False, 1)
    return {"run_id": run_id, "kind": "records", "job": j, "subject": j["label"], "trace": trace, "log": log,
            "decision": v.decision.value, "at": clock.now().isoformat()}
