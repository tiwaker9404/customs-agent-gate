"""Append-only, hash-chained audit log per tenant. Editing or deleting any row breaks verify().

Personal data never enters the chain; it lives in the vault table so it can be erased.
"""

from __future__ import annotations

import hashlib
import logging
import json
import threading
import time
from collections import defaultdict

from sqlalchemy import String, cast, delete, func, insert, literal, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError

from customs import db

GENESIS = "0" * 64
_LOCKS: dict[str, threading.Lock] = defaultdict(threading.Lock)  # one per workspace chain, within this process


def _digest(prev: str, payload: str) -> str:
    return hashlib.sha256((prev + payload).encode()).hexdigest()


class AuditLog:
    def __init__(self, engine: Engine | None = None, tenant: str = "default") -> None:
        self.engine = engine or db.make_engine("sqlite://")
        self.tenant = tenant
        self.on_append = None  # called after each entry lands (the audit export wakes up on it)

    def _appended(self) -> None:
        if self.on_append is not None:
            try:
                self.on_append()
            except Exception:  # an exporter problem must never fail a ruling
                logging.getLogger("customs.audit").warning("export hook failed for %s", self.tenant, exc_info=True)

    def append(self, action_id: str, decision: str, record: dict) -> str:
        payload = json.dumps(record, sort_keys=True, default=str)
        if db.is_postgres(self.engine):
            h = self._append_pg(action_id, decision, payload)
            self._appended()
            return h
        a = db.audit
        with _LOCKS[self.tenant], self.engine.begin() as c:
            if db.is_postgres(self.engine):  # serialize writers per tenant across processes
                c.execute(text("SELECT pg_advisory_xact_lock(hashtext(:t))"), {"t": "audit:" + self.tenant})
            last = c.execute(select(a.c.seq, a.c.hash).where(a.c.tenant == self.tenant)
                             .order_by(a.c.seq.desc()).limit(1)).first()
            seq, prev = (last[0] + 1, last[1]) if last else (1, GENESIS)
            h = _digest(prev, payload)
            c.execute(insert(a).values(tenant=self.tenant, seq=seq, action_id=action_id, decision=decision,
                                       payload=payload, prev_hash=prev, hash=h))
        self._appended()
        return h

    def _append_pg(self, action_id: str, decision: str, payload: str) -> str:
        """One statement, one round trip: read the last entry, hash, insert, all inside Postgres.

        The next seq and the previous hash come from subqueries in the INSERT itself, and the hash is computed by
        Postgres (sha256 of prev + payload, the same digest verify() checks). Two writers that read the same last
        entry collide on the (tenant, seq) primary key; the loser retries against the new last entry. So the chain
        can't fork, without a lock held across round trips. Within one process, appends to a chain queue on a lock.
        """
        a = db.audit
        mine = a.c.tenant == self.tenant
        prev = func.coalesce(select(a.c.hash).where(mine).order_by(a.c.seq.desc()).limit(1).scalar_subquery(), GENESIS)
        nxt = select(func.coalesce(func.max(a.c.seq), 0) + 1).where(mine).scalar_subquery()
        body = literal(payload, String)
        digest = func.encode(func.sha256(func.convert_to(cast(prev, String).concat(body), "UTF8")), "hex")
        stmt = insert(a).from_select(
            ["tenant", "seq", "action_id", "decision", "payload", "prev_hash", "hash"],
            select(literal(self.tenant, String), nxt, literal(action_id, String), literal(decision, String), body, prev, digest),
        ).returning(a.c.hash)
        with _LOCKS[self.tenant]:
            for attempt in range(40):
                try:
                    with self.engine.connect() as c:  # autocommit: no BEGIN or COMMIT round trips
                        h = c.execute(stmt).scalar_one()
                        if c.in_transaction():
                            c.commit()
                        return h
                except IntegrityError:  # another process appended first; go again from its entry
                    time.sleep(min(0.05, 0.002 * (attempt + 1)))
        raise RuntimeError("audit append kept colliding with other writers")

    def entries(self, limit: int = 200) -> list[dict]:
        a = db.audit
        with self.engine.connect() as c:
            rows = c.execute(select(a.c.seq, a.c.action_id, a.c.decision, a.c.payload, a.c.hash)
                             .where(a.c.tenant == self.tenant).order_by(a.c.seq.desc()).limit(limit)).all()
        return [{"seq": s, "action_id": aid, "decision": d, "record": json.loads(p), "hash": h}
                for s, aid, d, p, h in rows]

    def entries_after(self, seq: int, limit: int = 20) -> list[dict]:
        """Entries after `seq`, oldest first, with their chain hashes (what the audit export sends)."""
        a = db.audit
        with self.engine.connect() as c:
            rows = c.execute(select(a.c.seq, a.c.action_id, a.c.decision, a.c.payload, a.c.prev_hash, a.c.hash)
                             .where(a.c.tenant == self.tenant, a.c.seq > seq).order_by(a.c.seq).limit(limit)).all()
        return [{"seq": s, "action_id": aid, "decision": d, "record": json.loads(p), "prev_hash": ph, "hash": h}
                for s, aid, d, p, ph, h in rows]

    def entries_for(self, subject_id: str) -> list[dict]:
        a = db.audit
        with self.engine.connect() as c:
            rows = c.execute(select(a.c.seq, a.c.action_id, a.c.decision, a.c.payload)
                             .where(a.c.tenant == self.tenant, a.c.payload.like(f'%"subject_id": "{subject_id}"%'))
                             .order_by(a.c.seq)).all()
        return [{"seq": s, "action_id": aid, "decision": d, "record": json.loads(p)} for s, aid, d, p in rows]

    def find(self, action_id: str) -> dict | None:
        """The latest ruling recorded for an action id."""
        a = db.audit
        with self.engine.connect() as c:
            row = c.execute(select(a.c.seq, a.c.decision, a.c.payload)
                            .where(a.c.tenant == self.tenant, a.c.action_id == action_id)
                            .order_by(a.c.seq.desc())).first()
        return None if row is None else {"seq": row[0], "decision": row[1], "record": json.loads(row[2])}

    def count(self) -> int:
        with self.engine.connect() as c:
            return c.execute(select(func.count()).select_from(db.audit).where(db.audit.c.tenant == self.tenant)).scalar()

    def verify(self) -> tuple[bool, int | None]:
        """Returns (ok, first_bad_seq)."""
        a, prev = db.audit, GENESIS
        with self.engine.connect() as c:
            for seq, payload, prev_hash, h in c.execute(
                select(a.c.seq, a.c.payload, a.c.prev_hash, a.c.hash).where(a.c.tenant == self.tenant).order_by(a.c.seq)
            ):
                if prev_hash != prev or _digest(prev, payload) != h:
                    return False, seq
                prev = h
        return True, None

    # --- vault: personal data, outside the chain -------------------------------
    def vault_put(self, subject_id: str, action_id: str, data: dict) -> None:
        with self.engine.begin() as c:
            c.execute(insert(db.vault).values(tenant=self.tenant, subject_id=subject_id, action_id=action_id,
                                              payload=json.dumps(data, default=str)))

    def vault_get(self, subject_id: str) -> list[dict]:
        v = db.vault
        with self.engine.connect() as c:
            rows = c.execute(select(v.c.action_id, v.c.payload)
                             .where(v.c.tenant == self.tenant, v.c.subject_id == subject_id)).all()
        return [{"action_id": aid, **json.loads(p)} for aid, p in rows]

    def vault_erase(self, subject_id: str) -> int:
        v = db.vault
        with self.engine.begin() as c:
            return c.execute(delete(v).where(v.c.tenant == self.tenant, v.c.subject_id == subject_id)).rowcount
