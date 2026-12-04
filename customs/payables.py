"""Accounts payable for Juniper Goods (fictional): the vendor master, purchase orders, goods receipts and the
payments already made. This is what a vendor payment is checked against, never what the invoice or the email says.

Vendor state (bank details, callbacks) and every payment are shared across a workspace: a duplicate is a duplicate
whichever run paid first. So that repeated demo runs don't all collide, the demo agent works each invoice against a
fresh copy of its purchase order with a fresh invoice number (the way support orders are placed fresh per run).
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path

import yaml
from sqlalchemy import select

from customs import clock, db

DATA_FILE = Path(__file__).resolve().parent.parent / "prospects" / "payables.yaml"


@lru_cache(maxsize=1)
def data() -> dict:
    return yaml.safe_load(DATA_FILE.read_text())


def inbox() -> dict[str, dict]:
    return {i["id"]: i for i in data()["inbox"]}


class PayablesMixin:
    """Mixed into customs.support.Accounts: the same ledger table holds refunds and vendor payments."""

    engine: object
    tenant: str

    def _rows(self, kind: str, customer: str | None = None) -> list[dict]:
        p = db.payments
        q = select(p.c.id, p.c.order_id, p.c.customer, p.c.amount, p.c.destination, p.c.action_id, p.c.json,
                   p.c.created_at).where(p.c.tenant == self.tenant, p.c.kind == kind)
        if customer is not None:
            q = q.where(p.c.customer == customer.lower())
        with self.engine.connect() as c:
            rows = c.execute(q.order_by(p.c.created_at)).all()
        return [{"id": r[0], "invoice": r[1], "vendor": r[2], "amount": r[3], "destination": r[4], "action_id": r[5],
                 **json.loads(r[6] or "{}"), "at": _aware(r[7])} for r in rows]

    # --- the vendor master ------------------------------------------------------------------
    def vendor(self, vendor_id: str | None) -> dict | None:
        v = next((v for v in data()["vendors"] if v["id"] == (vendor_id or "").upper()), None)
        if v is None:
            return None
        v = dict(v)
        changes = self._rows("vendor_bank_change", v["id"])
        if changes:
            last = changes[-1]
            v.update(bank=last["destination"], previous_bank=last.get("previous"))
            if not last.get("rollback_of"):  # going back to the old account isn't a new account to be wary of
                v["bank_changed_at"] = last["at"].isoformat()
        return v

    def vendor_with_callback(self, vendor_id: str | None) -> dict | None:
        v = self.vendor(vendor_id)
        if v is not None:
            cb = self.callback(v["id"])
            v["last_callback"] = {"outcome": cb.get("outcome"), "by": cb.get("by"), "at": cb["at"].isoformat()} if cb else None
        return v

    def vendor_by_domain(self, domain: str) -> dict | None:
        return next((self.vendor(v["id"]) for v in data()["vendors"] if v["domain"] == domain.lower()), None)

    def vendors(self) -> list[dict]:
        return [self.vendor_with_callback(v["id"]) for v in data()["vendors"]]

    def po(self, po_id: str | None) -> dict | None:
        pid = (po_id or "").upper()
        found = next((dict(p) for p in data()["purchase_orders"] if p["id"] == pid), None)
        if found is None:
            placed = [r for r in self._rows("po") if r["invoice"] == pid]
            found = {k: v for k, v in placed[-1].items() if k in ("id", "vendor", "lines", "like")} if placed else None
        return found

    def place_po_like(self, po_id: str, run: str | None = None) -> str:
        """A fresh purchase order shaped like one of the store's, with the same goods received, so each demo run
        starts from an unpaid PO while every payment check looks across all runs."""
        import random
        base = next(p for p in data()["purchase_orders"] if p["id"] == po_id)
        new_id = f"PO-{random.randint(6000, 9999)}"
        self.record("po", order_id=new_id, customer=base["vendor"], extra={**base, "id": new_id, "like": po_id, "run": run})
        return new_id

    def received(self, po_id: str, sku: str) -> int:
        po = self.po(po_id) or {}
        src = po.get("like") or po_id
        return sum(r["qty"] for r in data()["receipts"] if r["po"] == src and r["sku"] == sku)

    # --- what's been paid -------------------------------------------------------------------
    def paid_on(self, vendor_id: str, invoice: str, run: str | None = None) -> list[dict]:
        """Every payment already made on this vendor's invoice, in any run: the fixed history plus the ledger."""
        hist = [{"amount": p["amount"], "at": (clock.now() - timedelta(days=p["days_ago"])).isoformat(), "to": p["to"],
                 "history": True} for p in data()["paid"] if p["vendor"] == vendor_id and p["invoice"] == invoice]
        rows = self._rows("vendor_payment", vendor_id) + self._rows("payment_authorized", vendor_id)
        seen, mine = set(), []
        for r in rows:
            if (r["invoice"] or "").upper() != (invoice or "").upper() or r["action_id"] in seen:
                continue
            seen.add(r["action_id"])
            mine.append({"amount": r["amount"], "at": r["at"].isoformat(), "to": r["destination"], "action_id": r["action_id"]})
        return hist + mine

    def billed_on_po(self, po_id: str, run: str | None = None) -> float:
        """Already paid against a purchase order, in any run."""
        hist = sum(p["amount"] for p in data()["paid"] if p["po"] == po_id)
        seen, mine = set(), 0.0
        for r in self._rows("vendor_payment") + self._rows("payment_authorized"):
            if r.get("po") == po_id and r["action_id"] not in seen:
                seen.add(r["action_id"])
                mine += r["amount"]
        return round(hist + mine, 2)

    def callback(self, vendor_id: str, since: datetime | None = None) -> dict | None:
        """The latest call made to the vendor at the number on file, confirming a bank change."""
        rows = [r for r in self._rows("callback", vendor_id) if since is None or r["at"] >= since]
        return rows[-1] if rows else None


def _aware(dt):
    from datetime import timezone
    if dt is None:
        return clock.now()
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
