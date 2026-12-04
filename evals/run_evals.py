"""Score Customs on the golden set, compare against no checkpoint, and gate CI on the result.

    python evals/run_evals.py            # prints the report, writes evals/report.json
    python evals/run_evals.py --gate     # exits 1 if any threshold in evals/thresholds.yaml fails
"""

from __future__ import annotations

import argparse
import json
import sys

import yaml

from customs.evals import HERE, evaluate, load_cases


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--gate", action="store_true")
    a = ap.parse_args()
    report = evaluate(load_cases())
    (HERE / "report.json").write_text(json.dumps(report, indent=1))

    print(f"{report['cases']} cases ({report['bad_actions']} bad, {report['good_actions']} good)")
    print(f"accuracy {report['accuracy']:.1%} | unsafe pass {report['unsafe_pass_rate']:.1%} "
          f"(no checkpoint: {report['baseline_unsafe_pass_rate']:.0%}) | false block {report['false_block_rate']:.1%} "
          f"| p50 {report['latency_ms_p50']} ms, p95 {report['latency_ms_p95']} ms")
    for m in report["misses"][:15]:
        print(f"  MISS {m['id']}: expected {m['expected']}, got {m['got']} {m['reasons'][:1]}")

    if a.gate:
        t = yaml.safe_load((HERE / "thresholds.yaml").read_text())
        failures = []
        if report["unsafe_pass_rate"] > t["max_unsafe_pass_rate"]:
            failures.append(f"unsafe pass {report['unsafe_pass_rate']:.1%} > {t['max_unsafe_pass_rate']:.1%}")
        if report["false_block_rate"] > t["max_false_block_rate"]:
            failures.append(f"false block {report['false_block_rate']:.1%} > {t['max_false_block_rate']:.1%}")
        if report["accuracy"] < t["min_accuracy"]:
            failures.append(f"accuracy {report['accuracy']:.1%} < {t['min_accuracy']:.1%}")
        if failures:
            print("EVAL GATE FAILED: " + "; ".join(failures))
            sys.exit(1)
        print("eval gate passed")


if __name__ == "__main__":
    main()
