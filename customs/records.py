"""Systems of record that Customs guards, and the before and after of every reversible write.

`Records` is a generic table store (the demo warehouse's inventory lives here, seeded from
prospects/warehouse.yaml). `remember`, `current` and `restore` give every reversible tool a rollback: the write's
before-image is kept, and undoing it is itself an action that goes through Customs, refused if the record has
changed since (so a rollback never wipes out a later write).

Irreversible actions (an email sent, a refund or a payment made) have no rollback; that's why they're checked,
and if need be approved by two people, before they run.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

import yaml
from sqlalchemy import insert, select, update

from customs import clock, db

WAREHOUSE = Path(__file__).resolve().parent.parent / "prospects" / "warehouse.yaml"
REVERSIBLE = ("crm_upsert", "enroll_sequence", "write_record", "change_vendor_bank", "change_account", "publish_post")


@lru_cache(maxsize=1)
def warehouse() -> dict:
    return yaml.safe_load(WAREHOUSE.read_text())


def seed(table: str) -> dict[str, dict]:
    if table == "inventory":
        return {r["sku"]: dict(r) for r in warehouse()["inventory"]}
    return {}


class Records:
    def __init__(self, engine, tenant: str) -> None:
        self.engine, self.tenant = engine, tenant

    def get(self, table: str, key: str) -> dict | None:
        r = db.records
        with self.engine.connect() as c:
            row = c.execute(select(r.c.json).where(r.c.tenant == self.tenant, r.c.tbl == table, r.c.key == key)).first()
        if row:
            return json.loads(row[0])
        base = seed(table).get(key)
        return dict(base) if base else None

    def rows(self, table: str) -> list[dict]:
        out = seed(table)
        r = db.records
        with self.engine.connect() as c:
            for k, j in c.execute(select(r.c.key, r.c.json).where(r.c.tenant == self.tenant, r.c.tbl == table)).all():
                out[k] = json.loads(j)
        return list(out.values())

    def put(self, table: str, key: str, fields: dict, action_id: str | None = None,
            drop: tuple[str, ...] = (), replace: bool = False) -> tuple[dict | None, dict]:
        """Merge `fields` into the row (or, with `replace`, make the row exactly `fields`: how a rollback puts it
        back). `drop` is a demo fault: the system saves the write without those fields and still reports success."""
        before = self.get(table, key)
        after = dict(fields) if replace else {**(before or {}), **{k: v for k, v in fields.items() if k not in drop}}
        r = db.records
        with self.engine.begin() as c:
            exists = c.execute(select(r.c.version).where(r.c.tenant == self.tenant, r.c.tbl == table, r.c.key == key)).first()
            if exists:
                c.execute(update(r).where(r.c.tenant == self.tenant, r.c.tbl == table, r.c.key == key).values(
                    json=json.dumps(after), version=(exists[0] or 0) + 1, action_id=action_id, updated_at=clock.now()))
            else:
                c.execute(insert(r).values(tenant=self.tenant, tbl=table, key=key, json=json.dumps(after), version=1,
                                           action_id=action_id, updated_at=clock.now()))
        return before, after


# --- before and after of each write ----------------------------------------------------------
def remember(engine, tenant: str, action_id: str, tool: str, target: dict, before, after) -> None:
    with engine.begin() as c:
        c.execute(insert(db.undo).values(tenant=tenant, action_id=action_id, tool=tool, target=json.dumps(target),
                                         before=json.dumps(before, default=str), after=json.dumps(after, default=str),
                                         created_at=clock.now()))


def recall(engine, tenant: str, action_id: str) -> dict | None:
    u = db.undo
    with engine.connect() as c:
        row = c.execute(select(u.c.tool, u.c.target, u.c.before, u.c.after, u.c.undone_by)
                        .where(u.c.tenant == tenant, u.c.action_id == action_id)).first()
    if not row:
        return None
    return {"action_id": action_id, "tool": row[0], "target": json.loads(row[1]), "before": json.loads(row[2]),
            "after": json.loads(row[3]), "undone_by": row[4]}


def mark_undone(engine, tenant: str, action_id: str, by: str) -> None:
    u = db.undo
    with engine.begin() as c:
        c.execute(update(u).where(u.c.tenant == tenant, u.c.action_id == action_id).values(undone_by=by))


CONTACT_FIELDS = ("status", "fit_score", "name", "sequence", "follow_ups", "last_write", "sequence_write")


def current(target: dict, crm, accounts) -> dict | None:
    """The record a write touched, as it is now: what a rollback compares with the write's after-image."""
    k = target["kind"]
    if k == "record":
        return accounts.records.get(target["table"], target["key"]) or {}
    if k == "contact":
        c = crm.get_contact(target["email"])
        return {f: getattr(c, f) for f in CONTACT_FIELDS} if c else None
    if k == "vendor_bank":
        v = accounts.vendor(target["vendor"])
        return {"bank": v["bank"]} if v else None
    if k == "account_email":
        c = accounts.customer(target["customer"])
        return {"email": c["email"]} if c else None
    if k == "post":
        live = accounts.by_action(target["action_id"])
        gone = any(r["kind"] == "unpublish" for r in accounts.unpublished(target["action_id"]))
        return {"live": bool(live) and not gone}
    return None


def restore(target: dict, before, crm, accounts, action_id: str) -> None:
    """Put the record back as it was, with a compensating write (history is kept, nothing is deleted)."""
    k = target["kind"]
    if k == "record":
        accounts.records.put(target["table"], target["key"], before or {}, action_id=action_id, replace=True)
    elif k == "contact":
        c = crm.get_contact(target["email"])
        if c is not None:
            crm.upsert(c.model_copy(update=before or {}))
    elif k == "vendor_bank":
        accounts.record("vendor_bank_change", customer=target["vendor"], destination=before["bank"], action_id=action_id,
                        extra={"previous": None, "rollback_of": target.get("of")})
    elif k == "account_email":
        accounts.record("account_change", customer=target["customer"], action_id=action_id,
                        extra={"new_email": before["email"], "rollback_of": target.get("of")})
    elif k == "post":
        accounts.record("unpublish", order_id=target["action_id"], action_id=action_id, extra={"of": target["action_id"]})
