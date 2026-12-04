"""Limits on a whole agent run, not just each action in it.

Each action can clear on its own and the run as a whole still be dangerous: an agent that read a web page someone
could have planted text in, then read a person's data, and now writes to the outside world is the shape of every
data-exfiltration attack (Meta's "Rule of Two": allow at most two of the three without a person). A loop that sends
forty emails or issues refund after refund is another. The book keeps a few counters per run_id and adds findings,
under Approval, when a run crosses a line. It holds only counts and flags, never content.

The counters live in the database (`run_sessions`), one row per (workspace, run). While one action of a run is
ruled, its row is locked (the upsert that reads it takes the row lock on Postgres), so two instances ruling two actions of the same run
take turns: the second one sees what the first recorded. A restart or a second instance never forgets a run.
"""

from __future__ import annotations

import contextlib
import random
import threading
from collections import defaultdict
from datetime import timedelta

from sqlalchemy import delete, select, update
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.engine import Engine

from customs import clock, db
from customs.models import Action, Decision, Finding

OUTWARD = {"send_email", "publish_post", "enroll_sequence", "issue_refund", "pay_invoice", "change_vendor_bank",
           "change_account"}
MONEY = {"issue_refund", "pay_invoice"}
KEEP = timedelta(days=7)  # a run untouched this long is forgotten
_FRESH = {"untrusted": False, "personal": False, "actions": 0, "money": 0.0}
_LOCKS: dict[tuple[str, str], threading.Lock] = defaultdict(threading.Lock)  # SQLite has no row locks


def _untrusted(action: Action) -> bool:
    return any(e.kind == "web" for e in action.evidence) or any(str(v).startswith("web") for v in action.provenance.values())


def _amount(action: Action) -> float:
    from customs.inspectors.approval import amount_of
    return amount_of(action)


def _abort(stack: contextlib.ExitStack, exc: BaseException) -> None:
    try:
        stack.__exit__(type(exc), exc, exc.__traceback__)
    except Exception:
        pass


class Run:
    """One run's counters, as read under its row lock. check() finds, record() changes; the book writes back."""

    def __init__(self, state: dict | None):
        self.state = dict(state) if state is not None else None
        self.dirty = False

    def check(self, action: Action, policy) -> list[Finding]:
        if self.state is None:  # the counters could not be read: fail closed on anything outward
            if action.run_id and action.tool in OUTWARD:
                return [Finding(inspector="approval", decision=Decision.HOLD,
                                reason="this run's limits could not be checked; failing closed",
                                details={"rule": "session_unavailable", "approvers": 1})]
            return []
        if not action.run_id:
            return []
        rules, s = policy.session, self.state
        out = []
        untrusted = s["untrusted"] or _untrusted(action)
        if rules.rule_of_two and action.tool in OUTWARD and untrusted and s["personal"]:
            out.append(Finding(inspector="approval", decision=Decision.HOLD,
                               reason="this run read untrusted web text and a person's data, and now writes outside; "
                                      "with all three in one run, a person decides (the Rule of Two)",
                               details={"rule": "rule_of_two", "approvers": 1}))
        if rules.max_actions is not None and action.tool in OUTWARD and s["actions"] >= rules.max_actions:
            out.append(Finding(inspector="approval", decision=Decision.HOLD,
                               reason=f"this run already took {s['actions']} actions, its limit; a person decides whether it goes on",
                               details={"rule": "session_actions", "approvers": 1}))
        if rules.max_money is not None and action.tool in MONEY:
            total = s["money"] + _amount(action)
            if total > rules.max_money:
                out.append(Finding(inspector="approval", decision=Decision.HOLD,
                                   reason=f"this run would move ${total:,.2f} in all, over its ${rules.max_money:,.2f} limit",
                                   details={"rule": "session_money", "approvers": 1}))
        return out

    def record(self, action: Action, decision: Decision) -> None:
        if not action.run_id or self.state is None:
            return
        s, before = self.state, dict(self.state)
        s["untrusted"] = s["untrusted"] or _untrusted(action)
        if action.tool in OUTWARD and decision in (Decision.CLEAR, Decision.HOLD):
            s["actions"] += 1
        if action.tool in MONEY and decision == Decision.CLEAR:
            s["money"] += _amount(action)
        self.dirty = s != before


class SessionBook:
    def __init__(self, engine: Engine, tenant: str):
        self.engine = engine
        self.tenant = tenant
        self._t = db.run_sessions

    def _key(self, run_id: str):
        return (self._t.c.tenant == self.tenant) & (self._t.c.run_id == run_id[:96])

    def _ensure(self, c, run_id: str) -> None:
        ins = (postgresql.insert if db.is_postgres(self.engine) else sqlite.insert)(self._t)
        c.execute(ins.values(tenant=self.tenant, run_id=run_id[:96], updated_at=clock.now(), **_FRESH)
                  .on_conflict_do_nothing())

    def _lock(self, run_id: str):
        return contextlib.nullcontext() if db.is_postgres(self.engine) else _LOCKS[(self.tenant, run_id)]

    @contextlib.contextmanager
    def guard(self, action: Action):
        """Hold this run's counters for the length of one ruling, and write back what record() changed."""
        if not action.run_id:
            yield Run(dict(_FRESH))
            return
        rid, t = action.run_id, self._t
        with self._lock(rid), contextlib.ExitStack() as stack:
            try:  # open the transaction and lock the run's row
                c = stack.enter_context(self.engine.begin())
                # one statement: make the row if it's new, lock it (an upsert locks the row it touches) and read it
                ins = (postgresql.insert if db.is_postgres(self.engine) else sqlite.insert)(t)
                row = c.execute(ins.values(tenant=self.tenant, run_id=rid[:96], updated_at=clock.now(), **_FRESH)
                                .on_conflict_do_update(index_elements=[t.c.tenant, t.c.run_id],
                                                       set_={"updated_at": clock.now()})
                                .returning(t.c.untrusted, t.c.personal, t.c.actions, t.c.money)).mappings().first()
            except Exception as exc:  # database down: the run is ruled as if over its limits
                print(f"[customs] run counters unavailable: {type(exc).__name__}", flush=True)
                _abort(stack, exc)  # roll the broken transaction back and return the connection
                yield Run(None)
                return
            run = Run(dict(row) if row else None)
            yield run  # the ruling happens here, with the row locked
            try:
                if run.dirty:
                    c.execute(update(t).where(self._key(rid)).values(updated_at=clock.now(), **run.state))
                if random.random() < 0.005:  # now and then, forget runs nobody has touched in a week
                    c.execute(delete(t).where(t.c.tenant == self.tenant, t.c.updated_at < clock.now() - KEEP))
            except Exception as exc:  # the ruling stands; the counters missed one action
                print(f"[customs] run counters not saved: {type(exc).__name__}", flush=True)
                _abort(stack, exc)

    def note_read(self, run_id: str | None) -> None:
        """The run read a person's data through Customs."""
        if not run_id:
            return
        with self._lock(run_id), self.engine.begin() as c:
            self._ensure(c, run_id)
            c.execute(update(self._t).where(self._key(run_id)).values(personal=True, updated_at=clock.now()))

    def state(self, run_id: str) -> dict:
        t = self._t
        with self.engine.connect() as c:
            row = c.execute(select(t.c.untrusted, t.c.personal, t.c.actions, t.c.money)
                            .where(self._key(run_id))).mappings().first()
        return dict(row) if row else dict(_FRESH)

    # Kept for callers that rule outside the gateway: one-shot check and record, each under the run's lock.
    def check(self, action: Action, policy) -> list[Finding]:
        with self.guard(action) as run:
            return run.check(action, policy)

    def record(self, action: Action, decision: Decision) -> None:
        with self.guard(action) as run:
            run.record(action, decision)
