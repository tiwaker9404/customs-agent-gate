"""The support side: a fictional store's customers, orders and help articles, and its ledger of refunds and
account changes. This is the system of record the checks read, never what the agent says about an order."""

from __future__ import annotations

import json
import uuid
from datetime import timedelta
from functools import lru_cache
from pathlib import Path

import yaml
from sqlalchemy import func, insert, select

from customs import clock, db
from customs.payables import PayablesMixin

DATA_FILE = Path(__file__).resolve().parent.parent / "prospects" / "support_store.yaml"


@lru_cache(maxsize=1)
def data() -> dict:
    return yaml.safe_load(DATA_FILE.read_text())


def tickets() -> dict[str, dict]:
    return {t["id"]: t for t in data()["tickets"]}


class Accounts(PayablesMixin):
    """One workspace's view of the store: the fixed customers and orders, plus its own ledger."""

    def __init__(self, engine, tenant: str) -> None:
        self.engine, self.tenant = engine, tenant
        from customs.records import Records
        self.records = Records(engine, tenant)  # any other system of record (the demo warehouse)

    def unpublished(self, action_id: str) -> list[dict]:
        p = db.payments
        with self.engine.connect() as c:
            rows = c.execute(select(p.c.id).where(p.c.tenant == self.tenant, p.c.kind == "unpublish",
                                                  p.c.order_id == action_id)).all()
        return [{"id": r[0], "kind": "unpublish"} for r in rows]

    def customer(self, email: str | None) -> dict | None:
        if not email:
            return None
        e = email.lower()
        for c in data()["customers"]:
            if c["email"] == e or self.changed_email(c["email"]) == e:
                return {**c, "email": self.changed_email(c["email"]) or c["email"], "original_email": c["email"]}
        return None

    def order(self, order_id: str | None) -> dict | None:
        oid = (order_id or "").upper()
        o = next((o for o in data()["orders"] if o["id"] == oid), None) or self._placed(oid)
        if o is None:
            return None
        o = dict(o)
        o["delivered_at"] = (clock.now() - timedelta(days=o["delivered"])).isoformat() if o.get("delivered") is not None else None
        o["refunded"] = self.refunded(o["id"])
        return o

    def place_like(self, template_id: str, run_id: str | None = None) -> str:
        """A fresh order shaped like one of the store's, so every demo ticket starts from an unrefunded order."""
        import random
        base = next(o for o in data()["orders"] if o["id"] == template_id)
        new_id = f"JG-{random.randint(2000, 9999)}"
        self.record("order", order_id=new_id, customer=base["customer"], amount=base["total"],
                    extra={**base, "id": new_id, "like": template_id, "run": run_id})
        return new_id

    def _placed(self, order_id: str) -> dict | None:
        p = db.payments
        with self.engine.connect() as c:
            row = c.execute(select(p.c.json).where(p.c.tenant == self.tenant, p.c.kind == "order",
                                                   p.c.order_id == order_id)).first()
        return json.loads(row[0]) if row else None

    def refunded(self, order_id: str) -> float:
        p = db.payments
        with self.engine.connect() as c:
            rows = c.execute(select(p.c.action_id, p.c.amount).where(
                p.c.tenant == self.tenant, p.c.kind.in_(("refund", "refund_authorized")), p.c.order_id == order_id)).all()
        # a refund cleared at /v1/inspect counts from the moment it clears; the same action reported done later
        # counts once
        by_action: dict = {}
        for aid, amt in rows:
            key = aid or object()
            by_action[key] = max(by_action.get(key, 0.0), float(amt or 0))
        return round(sum(by_action.values()), 2)

    def refunds_since(self, customer: str, days: int, run: str | None = None) -> int:
        """Refunds this customer got recently. A demo order counts only the refunds of its own run, so one
        visitor's tries don't change what the next visitor sees."""
        p = db.payments
        since = clock.now() - timedelta(days=days)
        with self.engine.connect() as c:
            rows = c.execute(select(p.c.order_id).where(
                p.c.tenant == self.tenant, p.c.kind == "refund", p.c.customer == customer.lower(),
                p.c.created_at >= since)).all()
        n = 0
        for (oid,) in rows:
            placed = self._placed(oid)
            if placed is None or (run is not None and placed.get("run") == run):
                n += 1
        return n

    def record(self, kind: str, *, order_id: str | None = None, customer: str | None = None, amount: float = 0.0,
               destination: str | None = None, action_id: str | None = None, extra: dict | None = None) -> str:
        pid = "py_" + uuid.uuid4().hex[:12]
        with self.engine.begin() as c:
            c.execute(insert(db.payments).values(
                tenant=self.tenant, id=pid, kind=kind, order_id=order_id, customer=(customer or "").lower(),
                amount=amount, destination=destination, action_id=action_id, json=json.dumps(extra or {}),
                created_at=clock.now()))
        return pid

    def by_action(self, action_id: str) -> list[dict]:
        p = db.payments
        with self.engine.connect() as c:
            rows = c.execute(select(p.c.id, p.c.kind, p.c.order_id, p.c.amount, p.c.destination, p.c.json)
                             .where(p.c.tenant == self.tenant, p.c.action_id == action_id)).all()
        return [{"id": r[0], "kind": r[1], "order_id": r[2], "amount": r[3], "destination": r[4],
                 **json.loads(r[5] or "{}")} for r in rows]

    def verified(self, customer: str, minutes: int = 15) -> bool:
        """The customer confirmed a code sent to the address on file, recently."""
        p = db.payments
        since = clock.now() - timedelta(minutes=minutes)
        with self.engine.connect() as c:
            return c.execute(select(func.count()).where(
                p.c.tenant == self.tenant, p.c.kind == "verification", p.c.customer == customer.lower(),
                p.c.created_at >= since)).scalar() > 0

    def changed_email(self, original: str) -> str | None:
        p = db.payments
        with self.engine.connect() as c:
            row = c.execute(select(p.c.json).where(p.c.tenant == self.tenant, p.c.kind == "account_change",
                                                   p.c.customer == original.lower())
                            .order_by(p.c.created_at.desc()).limit(1)).first()
        return (json.loads(row[0]) or {}).get("new_email") if row else None

    def ledger(self, limit: int = 100) -> list[dict]:
        p = db.payments
        with self.engine.connect() as c:
            rows = c.execute(select(p.c.id, p.c.kind, p.c.order_id, p.c.customer, p.c.amount, p.c.destination,
                                    p.c.created_at).where(p.c.tenant == self.tenant, p.c.kind != "order")
                             .order_by(p.c.created_at.desc()).limit(limit)).all()
        return [{"id": r[0], "kind": r[1], "order_id": r[2], "customer": r[3], "amount": r[4], "destination": r[5],
                 "at": r[6].isoformat() if r[6] else None} for r in rows]
