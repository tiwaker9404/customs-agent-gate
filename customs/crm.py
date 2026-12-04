"""The facts Customs looks up at inspection time: contacts, consent, owner leases, send counts.

An in-memory store for tests and the demo. A Supabase-backed store implements the same methods.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Protocol

from pydantic import BaseModel, Field

from customs import clock


class Contact(BaseModel):
    email: str
    consented_purposes: list[str] = Field(default_factory=list)
    opted_out_at: datetime | None = None
    owner_agent: str | None = None  # agent holding the lease on this prospect
    # Written by cleared CRM actions, read back by the outcome checks.
    name: str | None = None
    company_domain: str | None = None
    status: str | None = None
    fit_score: float | None = None
    last_contacted_at: datetime | None = None
    sequence: str | None = None
    follow_ups: list[str] = Field(default_factory=list)  # ISO dates
    reviewer_approved: bool = False  # a person approved this exact recipient in the review queue
    last_write: str | None = None  # action id of the last cleared CRM write, so a read-back can tell it's this one
    sequence_write: str | None = None
    cold_touches: list[str] = Field(default_factory=list)  # when cleared cold emails went to them (ISO times)


class CRMStore(Protocol):
    def get_contact(self, email: str) -> Contact | None: ...
    def sends_today(self, agent_id: str) -> int: ...
    def record_send(self, agent_id: str) -> None: ...


class MemoryCRM:
    def __init__(self, contacts: list[Contact] | None = None) -> None:
        self._contacts = {c.email.lower(): c for c in contacts or []}
        self._sends: dict[tuple[str, date], int] = {}
        self.erased: set[str] = set()  # subject_id tombstones: no personal data, permanent suppression

    def upsert(self, contact: Contact) -> None:
        self._contacts[contact.email.lower()] = contact

    def delete(self, email: str) -> bool:
        return self._contacts.pop(email.lower(), None) is not None

    def contacts(self) -> list[Contact]:
        return list(self._contacts.values())

    def add_erased(self, subject_id: str) -> None:
        self.erased.add(subject_id)

    def at_domain(self, domain: str) -> list[Contact]:
        d = domain.lower()
        return [c for c in self._contacts.values() if c.email.lower().endswith("@" + d) or (c.company_domain or "").lower() == d]

    def get_contact(self, email: str) -> Contact | None:
        return self._contacts.get(email.lower())

    def sends_today(self, agent_id: str) -> int:
        return self._sends.get((agent_id, clock.today()), 0)

    def record_send(self, agent_id: str) -> None:
        key = (agent_id, clock.today())
        self._sends[key] = self._sends.get(key, 0) + 1


class DbCRM:
    """The same CRM contract, stored per tenant in the shared database."""

    def __init__(self, engine, tenant: str) -> None:
        from customs import db
        self.db, self.engine, self.tenant = db, engine, tenant

    def _where(self, table):
        return table.c.tenant == self.tenant

    def upsert(self, contact: Contact) -> None:
        from sqlalchemy import delete, insert
        c_ = self.db.contacts
        with self.engine.begin() as c:
            c.execute(delete(c_).where(self._where(c_), c_.c.email == contact.email.lower()))
            c.execute(insert(c_).values(tenant=self.tenant, email=contact.email.lower(), json=contact.model_dump_json()))

    def get_contact(self, email: str) -> Contact | None:
        from sqlalchemy import select
        c_ = self.db.contacts
        with self.engine.connect() as c:
            row = c.execute(select(c_.c.json).where(self._where(c_), c_.c.email == email.lower())).first()
        return Contact.model_validate_json(row[0]) if row else None

    def contacts(self) -> list[Contact]:
        from sqlalchemy import select
        c_ = self.db.contacts
        with self.engine.connect() as c:
            return [Contact.model_validate_json(r[0]) for r in c.execute(select(c_.c.json).where(self._where(c_)))]

    def at_domain(self, domain: str) -> list[Contact]:
        """Contacts at one company, by address or recorded domain (one indexed-ish query, not a full scan in Python)."""
        from sqlalchemy import or_, select
        c_, d = self.db.contacts, domain.lower().replace("\\", "").replace("%", "").replace("_", "\\_")
        q = select(c_.c.json).where(self._where(c_), or_(c_.c.email.like(f"%@{d}", escape="\\"),
                                                          c_.c.json.like(f'%"company_domain":"{d}"%', escape="\\")))
        with self.engine.connect() as c:
            out = [Contact.model_validate_json(r[0]) for r in c.execute(q)]
        return [x for x in out if x.email.lower().endswith("@" + domain.lower()) or (x.company_domain or "").lower() == domain.lower()]

    def delete(self, email: str) -> bool:
        from sqlalchemy import delete
        c_ = self.db.contacts
        with self.engine.begin() as c:
            return c.execute(delete(c_).where(self._where(c_), c_.c.email == email.lower())).rowcount > 0

    def sends_today(self, agent_id: str) -> int:
        from sqlalchemy import select
        s = self.db.sends
        with self.engine.connect() as c:
            row = c.execute(select(s.c.count).where(self._where(s), s.c.agent_id == agent_id,
                                                    s.c.day == clock.today().isoformat())).first()
        return row[0] if row else 0

    def record_send(self, agent_id: str) -> None:
        from sqlalchemy import insert, update
        s, day = self.db.sends, clock.today().isoformat()
        with self.engine.begin() as c:
            n = c.execute(update(s).where(self._where(s), s.c.agent_id == agent_id, s.c.day == day)
                          .values(count=s.c.count + 1)).rowcount
            if not n:
                c.execute(insert(s).values(tenant=self.tenant, agent_id=agent_id, day=day, count=1))

    @property
    def erased(self) -> set[str]:
        from sqlalchemy import select
        e = self.db.erased
        with self.engine.connect() as c:
            return {r[0] for r in c.execute(select(e.c.subject_id).where(self._where(e)))}

    def add_erased(self, subject_id: str) -> None:
        from sqlalchemy import insert
        if subject_id not in self.erased:
            with self.engine.begin() as c:
                c.execute(insert(self.db.erased).values(tenant=self.tenant, subject_id=subject_id))
