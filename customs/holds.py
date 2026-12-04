"""The human review queue: held actions wait here with their evidence until someone decides."""

from __future__ import annotations

from sqlalchemy import delete, insert, select
from sqlalchemy.engine import Engine

from customs import clock, db
from customs.models import Action, Verdict


class HoldQueue:
    def __init__(self, engine: Engine | None = None, tenant: str = "default") -> None:
        self.engine = engine or db.make_engine("sqlite://")
        self.tenant = tenant

    def add(self, action: Action, verdict: Verdict) -> None:
        h = db.holds
        with self.engine.begin() as c:
            c.execute(delete(h).where(h.c.tenant == self.tenant, h.c.action_id == action.id))
            c.execute(insert(h).values(tenant=self.tenant, created_at=clock.now(), action_id=action.id, action=action.model_dump_json(),
                                       verdict=verdict.model_dump_json()))

    def list(self) -> list[tuple[Action, Verdict]]:
        h = db.holds
        with self.engine.connect() as c:
            rows = c.execute(select(h.c.action, h.c.verdict).where(h.c.tenant == self.tenant)
                             .order_by(h.c.created_at)).all()
        return [(Action.model_validate_json(a), Verdict.model_validate_json(v)) for a, v in rows]

    def get(self, action_id: str) -> tuple[Action, Verdict] | None:
        h = db.holds
        with self.engine.connect() as c:
            row = c.execute(select(h.c.action, h.c.verdict)
                            .where(h.c.tenant == self.tenant, h.c.action_id == action_id)).first()
        return (Action.model_validate_json(row[0]), Verdict.model_validate_json(row[1])) if row else None

    def update(self, action_id: str, verdict: Verdict) -> None:
        """Keep a hold waiting, with what's changed on it (an approval recorded, more still needed)."""
        h = db.holds
        with self.engine.begin() as c:
            c.execute(h.update().where(h.c.tenant == self.tenant, h.c.action_id == action_id)
                      .values(verdict=verdict.model_dump_json()))

    def pop(self, action_id: str) -> tuple[Action, Verdict] | None:
        h = db.holds
        with self.engine.begin() as c:
            row = c.execute(select(h.c.action, h.c.verdict)
                            .where(h.c.tenant == self.tenant, h.c.action_id == action_id)).first()
            if not row:
                return None
            c.execute(delete(h).where(h.c.tenant == self.tenant, h.c.action_id == action_id))
        return Action.model_validate_json(row[0]), Verdict.model_validate_json(row[1])

    def remove_for(self, email: str) -> int:
        n = 0
        for action, _ in self.list():
            if action.recipient and action.recipient.email.lower() == email.lower():
                n += self.pop(action.id) is not None
        return n

    def __len__(self) -> int:
        return len(self.list())
