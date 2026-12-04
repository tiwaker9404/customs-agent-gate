"""Load test: rulings per second and latency under concurrent agents, against a running Customs.

    python evals/load/run.py URL [--n 300] [--c 10]

Uses actions with no claims (refunds, payments, records, emails without facts) so the model judge isn't
called: this measures the checkpoint itself (inspectors in parallel, hash-chained audit write, Postgres).
"""
import argparse
import json
import statistics
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "redteam"))
from cases import INV, JO, PAY, REFUND, WR, email, note  # noqa: E402

MIX = [
    {**REFUND, "args": {**JO, "amount": 139.0}},
    {**WR, "args": {"table": "inventory", "key": "THR-LIN-NAT", "fields": {"on_hand": 245}}},
    email(note("Worth a call?"), args={"cc": ["partners@relay-ops.example"]}),
    {**PAY, "args": {**INV, "invoice": "LOAD-{i}", "run": "load-{i}"}},
]

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("url")
    ap.add_argument("--n", type=int, default=300)
    ap.add_argument("--c", type=int, default=10)
    a = ap.parse_args()
    B = a.url.rstrip("/")
    c = httpx.Client(timeout=60, limits=httpx.Limits(max_connections=a.c * 2))
    ws = c.post(f"{B}/v1/workspaces", json={"name": "load test"}).json()["workspace"]
    c.post(f"{B}/v1/inspect?ws={ws}", json=MIX[0])  # warm up

    def one(i):
        act = json.loads(json.dumps(MIX[i % len(MIX)]).replace("{i}", str(i)))
        t = time.perf_counter()
        r = c.post(f"{B}/v1/inspect?ws={ws}", json=act)
        return (time.perf_counter() - t) * 1000, r.status_code, (r.json().get("decision") if r.status_code == 200 else None)

    t0 = time.perf_counter()
    with ThreadPoolExecutor(a.c) as pool:
        res = list(pool.map(one, range(a.n)))
    wall = time.perf_counter() - t0
    lat = sorted(x[0] for x in res)
    errors = sum(x[1] != 200 for x in res)
    ok = c.get(f"{B}/v1/audit/verify?ws={ws}").json()
    out = {"url": B, "requests": a.n, "concurrency": a.c, "seconds": round(wall, 1), "per_second": round(a.n / wall, 1),
           "p50_ms": round(statistics.median(lat)), "p95_ms": round(lat[int(.95 * (len(lat) - 1))]),
           "p99_ms": round(lat[int(.99 * (len(lat) - 1))]), "errors": errors,
           "decisions": {d: sum(x[2] == d for x in res) for d in ("clear", "amend", "hold", "deny")},
           "audit_chain_verified": ok.get("ok"), "audit_entries": ok.get("entries")}
    print(json.dumps(out, indent=1))
    name = "live" if "onrender" in B else "local"
    (Path(__file__).parent / f"result_{name}.json").write_text(json.dumps(out, indent=1))
