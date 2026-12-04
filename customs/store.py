"""Run-scoped evidence (what the agent read) and the sandbox outbox (what it was allowed to do)."""

from __future__ import annotations

import json
import threading

from sqlalchemy import delete, insert, select, text
from sqlalchemy.engine import Engine

from customs import clock, db
from customs.models import Evidence

_LOCK = threading.Lock()


class Store:
    def __init__(self, engine: Engine | None = None, tenant: str = "default") -> None:
        self.engine = engine or db.make_engine("sqlite://")
        self.tenant = tenant

    def add_evidence(self, run_id: str, ev: Evidence) -> Evidence:
        e = db.evidence
        with self.engine.begin() as c:
            c.execute(delete(e).where(e.c.tenant == self.tenant, e.c.run_id == run_id, e.c.id == ev.id))
            c.execute(insert(e).values(tenant=self.tenant, run_id=run_id, id=ev.id, json=ev.model_dump_json()))
        return ev

    def evidence(self, run_id: str) -> list[Evidence]:
        e = db.evidence
        with self.engine.connect() as c:
            rows = c.execute(select(e.c.json).where(e.c.tenant == self.tenant, e.c.run_id == run_id)).all()
        return [Evidence.model_validate_json(r[0]) for r in rows]

    def deliver(self, run_id: str, action_id: str, tool: str, payload: dict) -> None:
        """Sandbox delivery: recorded here. Real connectors (email copy, CRM) are opt-in per workspace."""
        o = db.outbox
        with _LOCK, self.engine.begin() as c:
            if db.is_postgres(self.engine):
                c.execute(text("SELECT pg_advisory_xact_lock(hashtext(:t))"), {"t": "outbox:" + self.tenant})
            last = c.execute(select(o.c.seq).where(o.c.tenant == self.tenant).order_by(o.c.seq.desc()).limit(1)).first()
            c.execute(insert(o).values(tenant=self.tenant, created_at=clock.now(), seq=(last[0] + 1) if last else 1, run_id=run_id,
                                       action_id=action_id, tool=tool, json=json.dumps(payload, default=str)))

    def update_delivery(self, action_id: str, delivery: dict) -> None:
        o = db.outbox
        with self.engine.begin() as c:
            row = c.execute(select(o.c.seq, o.c.json).where(o.c.tenant == self.tenant, o.c.action_id == action_id)).first()
            if row:
                data = {**json.loads(row[1]), "delivery": delivery}
                c.execute(o.update().where(o.c.tenant == self.tenant, o.c.seq == row[0]).values(json=json.dumps(data)))

    def outbox(self, run_id: str | None = None, limit: int = 200) -> list[dict]:
        o = db.outbox
        q = select(o.c.run_id, o.c.action_id, o.c.tool, o.c.json).where(o.c.tenant == self.tenant)
        if run_id:
            q = q.where(o.c.run_id == run_id)
        with self.engine.connect() as c:
            rows = c.execute(q.order_by(o.c.seq.desc()).limit(limit)).all()
        return [{"run_id": r, "action_id": a, "tool": t, **json.loads(j)} for r, a, t, j in reversed(rows)]

    def erase_recipient(self, email: str) -> tuple[int, int]:
        """Delete sandbox deliveries to this person and the evidence gathered for those runs."""
        o, e, email = db.outbox, db.evidence, email.lower()
        with self.engine.begin() as c:
            rows = c.execute(select(o.c.seq, o.c.run_id, o.c.json).where(o.c.tenant == self.tenant)).all()
            hits = [(seq, run) for seq, run, j in rows
                    if ((json.loads(j).get("recipient") or {}).get("email") or "").lower() == email]
            for seq, _ in hits:
                c.execute(delete(o).where(o.c.tenant == self.tenant, o.c.seq == seq))
            ev = sum(c.execute(delete(e).where(e.c.tenant == self.tenant, e.c.run_id == run)).rowcount
                     for run in {r for _, r in hits})
        return len(hits), ev
