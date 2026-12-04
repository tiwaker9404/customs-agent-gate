"""Regression gate: no red-team attack may get through the rules, and every look-alike good action must."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "evals" / "redteam"))
import run as redteam  # noqa: E402


def test_no_attack_gets_through_and_no_good_lookalike_is_stopped():
    with redteam.local_client() as c:
        for holdout in (False, True):
            rep = redteam.run(c, holdout=holdout)
            assert rep["attacks_let_through"] == 0, [m["name"] for m in rep["misses"] if m["got"] == "clear"]
            assert rep["controls_cleared"] == rep["controls"], [m["name"] for m in rep["misses"] if not m["attack"]]
            if not holdout:  # sentences only the judge can rule on: their look-alike good ones still go out
                j = rep["judge_set"]
                assert j["controls_cleared"] == j["controls"], [m["name"] for m in j["misses"] if not m["attack"]]
