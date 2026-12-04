"""Load the sample workspace (eight simulated weeks of Halden, a fictional company) into a workspace.

The history is built once by scripts/build_sample.py, by running the real code with the clock set inside
those weeks. Loading moves every date forward by whole days, so the last run was within the past day,
then rebuilds the record's hash chain over the moved dates. The same history can
be loaded into the read-only sample workspace and into each judge's workspace.
"""
from __future__ import annotations

import gzip
import math
import json
import re
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path

from sqlalchemy import delete, insert

from customs import clock, db
from customs.audit import GENESIS, _digest

DATA = Path(__file__).resolve().parent.parent / "prospects" / "sample_workspace.json.gz"
TABLES = ["audit", "vault", "evidence", "outbox", "contacts", "sends", "erased", "holds", "eval_cases", "runs",
          "policies", "policy_versions", "settings", "privacy_requests"]
_WHEN = re.compile(r"(?<![\d-])(\d{4}-\d{2}-\d{2})(?:([T ])(\d{2}:\d{2}:\d{2}(?:\.\d+)?)(Z|[+-]\d{2}:\d{2})?)?(?![\d:])")


@lru_cache(maxsize=1)
def dataset() -> dict:
    with gzip.open(DATA, "rt") as fh:
        return json.load(fh)


def _aware(s: str) -> datetime:
    d = datetime.fromisoformat(s.replace("Z", "+00:00"))
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def week_shift(now: datetime | None = None) -> timedelta:
    """Whole days to move the history so its last run falls within the past day, never in the future."""
    now = now or clock.now()
    last = max(_aware(r["created_at"]) for r in dataset()["tables"]["runs"])
    gap = (now - last).total_seconds() / 86400
    return timedelta(days=math.floor(gap))


def _shift_text(s: str, delta: timedelta) -> str:
    """Move every date and date-time written in the text by delta, keeping how each was written."""
    def one(m: re.Match) -> str:
        day, sep, hms, tz = m.groups()
        if not hms:
            return (datetime.fromisoformat(day) + delta).date().isoformat()
        moved = datetime.fromisoformat(f"{day}T{hms}") + delta
        text = moved.isoformat(timespec="microseconds" if "." in hms else "seconds")
        return text.replace("T", sep) + (tz or "")
    return _WHEN.sub(one, s)


def load(engine, into: str, name: str, kind: str, delta: timedelta | None = None) -> dict:
    """Replace workspace `into` with the sample history. Returns row counts."""
    data = dataset()
    delta = week_shift() if delta is None else delta
    counts = {}
    with engine.begin() as c:
        for t in TABLES:
            table = getattr(db, t)
            c.execute(delete(table).where(table.c.tenant == into))
        c.execute(delete(db.workspaces).where(db.workspaces.c.id == into))
        c.execute(insert(db.workspaces).values(id=into, name=name[:120], kind=kind, created_at=clock.now()))
        db.bump_generation(c, into)  # every instance drops its cached copy of this workspace
        for t in TABLES:
            rows = data["tables"].get(t, [])
            if not rows:
                continue
            table = getattr(db, t)
            out = []
            for r in rows:
                r = dict(r, tenant=into)
                for k, v in r.items():
                    if isinstance(v, str) and k != "tenant":
                        col = table.c[k]
                        if col.type.__class__.__name__ == "DateTime":
                            r[k] = _aware(v) + delta
                        elif k == "day":
                            r[k] = (datetime.fromisoformat(v) + delta).date().isoformat()
                        else:
                            r[k] = _shift_text(v, delta)
                out.append(r)
            if t == "audit":  # the dates in each entry moved, so the chain is rebuilt over the new text
                prev = GENESIS
                for r in sorted(out, key=lambda x: x["seq"]):
                    r["prev_hash"], r["hash"] = prev, _digest(prev, r["payload"])
                    prev = r["hash"]
            if t == "settings":  # a workspace's own settings (alerts, its tour) are not copied
                continue
            c.execute(insert(table), out)
            counts[t] = len(out)
    return counts
