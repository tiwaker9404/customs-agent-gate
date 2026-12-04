"""Workspaces: each judge or customer gets an isolated tenant with its own policy, CRM, queue and log.

The owner's workspace (CUSTOMS_OWNER_WORKSPACE, a secret id) is the only one whose cleared actions
reach real systems: an email copy to the owner's own inbox and a HubSpot contact write.
"""

from __future__ import annotations

import os
import re
import secrets
import threading
import time
from collections import OrderedDict, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from customs.models import Decision
from sqlalchemy import delete, func, insert, select, text, update
from sqlalchemy.engine import Engine

from customs import clock, db
from customs.inspectors import default_inspectors
from customs.judge import shared_judge
from customs.audit import AuditLog
from customs.connectors import HubSpot, Salesforce
from customs.crm import Contact, DbCRM
from customs.gateway import Customs
from customs.holds import HoldQueue
from customs.mailer import Mailer
from customs.policy import Policy
from customs.store import Store
from customs.toolbox import Toolbox

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_POLICY = (ROOT / "policies" / "default.yaml").read_text()
DEMO = "demo"
RESERVED_TLDS = {"example", "test", "invalid", "localhost"}


@dataclass
class Workspace:
    id: str
    gate: Customs
    store: Store
    toolbox: Toolbox
    is_owner: bool
    kind: str = "sandbox"   # sandbox, owner, sample (read-only) or judge
    name: str = ""
    engine: Engine | None = None  # where the run limits are counted; in memory only when there is none
    runs: list = field(default_factory=list)  # in-memory fallback: (timestamp, visitor) pairs

    def allow_run(self, per_hour: int, visitor: str | None = None, per_visitor: int | None = None) -> bool:
        """Sliding one-hour window for the workspace, and optionally for each visitor in it.

        Counted in the database (`run_charges`), so a restart or a second instance doesn't reset the limit.
        On Postgres an advisory lock per workspace makes count-then-add one step across instances."""
        now = time.time()
        if self.engine is None:
            self.runs = [r for r in self.runs if now - r[0] < 3600]
            if len(self.runs) >= per_hour or (visitor and per_visitor is not None
                                               and sum(1 for _, v in self.runs if v == visitor) >= per_visitor):
                return False
            self.runs.append((now, visitor))
            return True
        rc, tag = db.run_charges, _visitor_tag(visitor)
        with _CHARGE_LOCKS[self.id], self.engine.begin() as c:
            if db.is_postgres(self.engine):
                c.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": "runs:" + self.id})
            c.execute(delete(rc).where(rc.c.tenant == self.id, rc.c.at < now - 3600))
            mine = rc.c.tenant == self.id
            if c.execute(select(func.count()).select_from(rc).where(mine)).scalar_one() >= per_hour:
                return False
            if tag and per_visitor is not None and c.execute(
                    select(func.count()).select_from(rc).where(mine, rc.c.visitor == tag)).scalar_one() >= per_visitor:
                return False
            c.execute(insert(rc).values(tenant=self.id, id=secrets.token_hex(16), visitor=tag, at=now))
        return True


_CHARGE_LOCKS: dict[str, threading.Lock] = defaultdict(threading.Lock)


def _visitor_tag(visitor: str | None) -> str | None:
    """A keyed fingerprint of the visitor's address: enough to count them, not enough to recover the address."""
    if not visitor:
        return None
    import hashlib
    import hmac
    from customs.privacy import subject_key
    return "v_" + hmac.new(subject_key(), b"visitor:" + visitor.encode(), hashlib.sha256).hexdigest()[:30]


class Workspaces:
    def __init__(self, engine: Engine | None = None) -> None:
        self.engine = engine or db.make_engine_safe()
        self.owner = os.getenv("CUSTOMS_OWNER_WORKSPACE") or None
        self.runs_per_hour = int(os.getenv("CUSTOMS_RUNS_PER_HOUR", "60"))  # a private workspace
        # The shared demo is used by many people at once, so it is limited per visitor, under a high ceiling.
        self.demo_runs_per_hour = int(os.getenv("CUSTOMS_DEMO_RUNS_PER_HOUR", "400"))
        self.demo_runs_per_visitor = int(os.getenv("CUSTOMS_DEMO_RUNS_PER_VISITOR", "40"))
        self._cache: OrderedDict[str, Workspace] = OrderedDict()
        self._gens: dict[str, int] = {}     # the generation each cached workspace was built at
        self._checked: dict[str, float] = {}  # when each cached workspace's generation was last checked
        # How often a cached workspace is checked against the database for changes made on another instance.
        # 0 checks on every request (one primary-key read); a rules change reaches every instance at once.
        self._check_s = float(os.getenv("CUSTOMS_WORKSPACE_CHECK_S", "0"))
        self._max_cache = int(os.getenv("CUSTOMS_WORKSPACE_CACHE_MAX", "64"))
        self._pool = ThreadPoolExecutor(max_workers=int(os.getenv("CUSTOMS_INSPECTOR_WORKERS", "32")))
        self._lock = threading.Lock()
        self.mailer, self.hubspot, self.salesforce = Mailer(), HubSpot(), Salesforce()
        from customs.slack_app import Slack
        from customs.stripe_pay import Stripe
        from customs.sheets import Sheets
        from customs.twilio_verify import Twilio
        self.stripe, self.slack, self.sheets, self.twilio = Stripe(), Slack(), Sheets(), Twilio()
        from customs.export import Exporter
        self.exporter = Exporter(self)
        for ws in filter(None, [DEMO, self.owner]):
            self.ensure(ws, name="Demo" if ws == DEMO else "Owner")

    # --- lifecycle ----------------------------------------------------------------
    def exists(self, ws: str) -> bool:
        with self.engine.connect() as c:
            return c.execute(select(db.workspaces.c.id).where(db.workspaces.c.id == ws)).first() is not None

    def ensure(self, ws: str, name: str = "Workspace") -> None:
        if self.exists(ws):
            return
        with self.engine.begin() as c:
            c.execute(insert(db.workspaces).values(id=ws, name=name, kind="owner" if ws == self.owner else "sandbox"))
            c.execute(insert(db.policies).values(tenant=ws, yaml=DEFAULT_POLICY))
        crm = DbCRM(self.engine, ws)
        for email in ["dana@northwind.example"]:
            crm.upsert(Contact(email=email, consented_purposes=["cold_outreach"]))

    def create(self, name: str = "Workspace") -> str:
        ws = "ws_" + secrets.token_urlsafe(8).replace("-", "").replace("_", "")[:10].lower()
        self.ensure(ws, name=name[:120])
        return ws

    def get(self, ws: str) -> Workspace:
        """The workspace, built once and cached; rebuilt when another instance changed it since."""
        now = time.monotonic()
        gen = None
        if ws in self._cache and now - self._checked.get(ws, 0.0) >= self._check_s:
            with self.engine.connect() as c:  # outside the lock: one read, not a queue behind other workspaces
                gen = db.generation(c, ws)
        with self._lock:
            w = self._cache.get(ws)
            if w is not None and (gen is None or gen == self._gens.get(ws)):
                self._cache.move_to_end(ws)
                if gen is not None:
                    self._checked[ws] = now
                return w
            if w is None and not self.exists(ws):
                raise KeyError(ws)
            if gen is None:
                with self.engine.connect() as c:
                    gen = db.generation(c, ws)
            w = self._build(ws)  # read after the generation, so a change in between shows up next time
            self._cache[ws], self._gens[ws], self._checked[ws] = w, gen, now
            self._cache.move_to_end(ws)
            while len(self._cache) > self._max_cache:
                old, _ = self._cache.popitem(last=False)
                self._gens.pop(old, None)
                self._checked.pop(old, None)
            return w

    def _build(self, ws: str) -> Workspace:
        policy = Policy.model_validate(yaml.safe_load(self.policy_yaml(ws)) or {})
        policy.version = f"v{self.policy_version(ws)}"  # verdicts name the exact rules version that decided them
        audit = AuditLog(self.engine, ws)
        from customs.support import Accounts
        gate = Customs(policy=policy, crm=DbCRM(self.engine, ws), audit=audit, holds=HoldQueue(self.engine, ws),
                       inspectors=default_inspectors(judge=shared_judge(self.engine)), accounts=Accounts(self.engine, ws),
                       pool=self._pool)
        if ws == self.owner and self.sheets.enabled:  # the warehouse table lives in a real Google Sheet
            from customs.sheets import SheetRecords
            gate.accounts.records = SheetRecords(gate.accounts.records, self.sheets)
        store = Store(self.engine, ws)
        from customs import alerts
        def on_hold(action, verdict) -> None:
            alerts.notify(self.engine, ws, "hold", who=action.recipient.email if action.recipient else action.tool,
                          reasons=[f.reason for f in verdict.findings if f.decision != Decision.CLEAR])
            if ws == self.owner:
                self.slack.post_hold(action, verdict)
        gate.on_hold = on_hold
        audit.on_append = lambda: self.exporter.kick(ws) if gate.policy.audit_export is not None else None
        with self.engine.connect() as c:
            row = c.execute(select(db.workspaces.c.kind, db.workspaces.c.name).where(db.workspaces.c.id == ws)).first()
        kind, name = (row or ("sandbox", ""))
        return Workspace(ws, gate, store, Toolbox(gate, store), is_owner=(ws == self.owner), kind=kind or "sandbox",
                         name=name or "", engine=self.engine)

    # --- policy -------------------------------------------------------------------
    def policy_yaml(self, ws: str) -> str:
        with self.engine.connect() as c:
            row = c.execute(select(db.policies.c.yaml).where(db.policies.c.tenant == ws)).first()
        return row[0] if row else DEFAULT_POLICY

    def set_policy(self, ws: str, text: str, author: str = "web", note: str = "",
                   confirm: bool = False) -> dict:
        """Save a new version of the rules, after replaying the built cases under both versions.

        Raises NeedsConfirmation when the change would let through something the current rules stop.
        """
        from customs import rule_history as rh
        pol = Policy.model_validate(yaml.safe_load(text) or {})  # raises on invalid policy
        if pol.audit_export is not None:  # never stream the record to an internal address
            from customs.export import check_url
            check_url(pol.audit_export.url)
        current = self.policy_yaml(ws)
        if text.strip() == current.strip():
            return {"version": self.policy_version(ws), "unchanged": True}
        self._seed_history(ws, current)
        change = rh.impact(current, text)
        if change["now_let_through"] and not confirm:
            raise rh.NeedsConfirmation(change)
        summary = {k: change[k] for k in ("cases", "changed", "now_let_through", "now_stopped",
                                           "let_through_by_type", "stopped_by_type")}
        n = rh.record(self.engine, ws, text, author, note, summary)
        with self.engine.begin() as c:
            c.execute(update(db.policies).where(db.policies.c.tenant == ws).values(yaml=text))
            db.bump_generation(c, ws)  # every other instance rebuilds this workspace on its next request
        self.get(ws).gate.audit.append(f"policy:v{n}", "policy_change", {
            "version": n, "sha256": rh.fingerprint(text), "author": author, "note": note,
            "previous_sha256": rh.fingerprint(current), "confirmed_risk": bool(change["now_let_through"]),
            "impact": summary, "at": clock.now().isoformat()})
        with self._lock:
            self._cache.pop(ws, None)
        return {"version": n, "impact": change}

    def forget(self, ws: str) -> None:
        """Drop the cached workspace here and on every other instance, so the next request reads it fresh."""
        with self.engine.begin() as c:
            db.bump_generation(c, ws)
        with self._lock:
            self._cache.pop(ws, None)

    def reset(self, ws: str) -> dict:
        """Empty a sandbox workspace's records (keeping the workspace and its rules)."""
        from sqlalchemy import delete
        counts = {}
        with self.engine.begin() as c:
            for t in (db.audit, db.vault, db.evidence, db.outbox, db.contacts, db.sends, db.erased, db.holds, db.eval_cases,
                      db.runs, db.rulings, db.payments, db.records, db.undo, db.data_access, db.run_sessions,
                      db.run_charges):
                counts[t.name] = c.execute(delete(t).where(t.c.tenant == ws)).rowcount
            db.bump_generation(c, ws)
        with self._lock:
            self._cache.pop(ws, None)
        return counts

    def _seed_history(self, ws: str, current: str) -> None:
        """Workspaces created before versioning get their current rules recorded as version 1."""
        from customs import rule_history as rh
        if rh.latest(self.engine, ws) == 0:
            rh.record(self.engine, ws, current, "Customs", "Starting rules", None)

    def policy_version(self, ws: str) -> int:
        from customs import rule_history as rh
        return rh.latest(self.engine, ws) or 1

    # --- real-world connectors (owner workspace only) ------------------------------
    def connect_out(self, w: Workspace, run_id: str, deliver: bool) -> list[dict]:
        if not w.is_owner:
            return []
        out = []
        for o in w.store.outbox(run_id):
            r = o.get("recipient") or {}
            if o["tool"] == "send_email" and deliver:
                d = self.mailer.deliver_copy(r.get("email", ""), o.get("subject"), o.get("body"), o["action_id"],
                                             run_id=run_id)
            elif o["tool"] == "crm_upsert":
                site = r.get("company_domain") and f"https://{r['company_domain']}"
                writes = []
                if self.hubspot.enabled:
                    writes.append(self.hubspot.upsert_contact(self.crm_email(r.get("email", "")), r.get("company"), site))
                if self.salesforce.enabled:
                    writes.append(self.salesforce.upsert_contact(self.crm_email(r.get("email", "")), r.get("company"),
                                                                 site, name=r.get("name")))
                if not writes:
                    writes.append(self.hubspot.upsert_contact(self.crm_email(r.get("email", "")), r.get("company"), site))
                for d in writes:
                    w.store.update_delivery(o["action_id"], d)
                    out.append({"tool": o["tool"], **d})
                continue
            else:
                continue
            w.store.update_delivery(o["action_id"], d)
            out.append({"tool": o["tool"], **d})
        return out

    # --- API keys: shown once, stored as a SHA-256 hash ----------------------------------
    @staticmethod
    def key_scope(raw: str) -> str:
        return "admin" if (raw or "").startswith("cus_ad_") else "agent"

    def create_key(self, ws: str, name: str, scope: str = "agent") -> dict:
        import hashlib
        import secrets
        from sqlalchemy import insert
        tag = "cus_ad_" if scope == "admin" else "cus_ag_"
        raw = tag + secrets.token_urlsafe(24)
        with self.engine.begin() as c:
            c.execute(insert(db.api_keys).values(key_hash=hashlib.sha256(raw.encode()).hexdigest(), workspace=ws,
                                                 name=name[:120], prefix=raw[:14]))
        return {"key": raw, "prefix": raw[:14], "name": name, "scope": "admin" if scope == "admin" else "agent"}

    def keys(self, ws: str) -> list[dict]:
        from sqlalchemy import select
        k = db.api_keys
        with self.engine.connect() as c:
            rows = c.execute(select(k.c.prefix, k.c.name, k.c.created_at, k.c.last_used_at)
                             .where(k.c.workspace == ws).order_by(k.c.created_at)).all()
        return [{"prefix": p, "name": n, "scope": "admin" if (p or "").startswith("cus_ad_") else "agent",
                 "created_at": a, "last_used_at": u} for p, n, a, u in rows]

    def revoke_key(self, ws: str, prefix: str) -> bool:
        from sqlalchemy import delete
        k = db.api_keys
        with self.engine.begin() as c:
            return c.execute(delete(k).where(k.c.workspace == ws, k.c.prefix == prefix)).rowcount > 0

    def key_name(self, raw: str) -> str | None:
        """The name an API key was issued under: who is acting, when a person reviews through the API."""
        import hashlib
        from sqlalchemy import select
        k = db.api_keys
        with self.engine.connect() as c:
            row = c.execute(select(k.c.name).where(k.c.key_hash == hashlib.sha256(raw.encode()).hexdigest())).first()
        return row[0] if row else None

    def resolve_key(self, raw: str) -> str | None:
        import hashlib
        from datetime import datetime, timezone
        from sqlalchemy import select, update
        k, h = db.api_keys, hashlib.sha256(raw.encode()).hexdigest()
        with self.engine.begin() as c:
            row = c.execute(select(k.c.workspace).where(k.c.key_hash == h)).first()
            if row:
                c.execute(update(k).where(k.c.key_hash == h).values(last_used_at=datetime.now(timezone.utc)))
        return row[0] if row else None

    def crm_email(self, email: str) -> str:
        """Fictional demo contacts (.example, .test) get a plus-address of the owner's own inbox,
        so the real CRM accepts the record and it never points at anyone else."""
        local, _, domain = email.partition("@")
        if domain.rsplit(".", 1)[-1] not in RESERVED_TLDS or not self.mailer.allow:
            return email
        owner_local, _, owner_domain = self.mailer.allow[0].partition("@")
        tag = re.sub(r"[^a-z0-9-]", "-", f"{local}-{domain.split('.')[0]}".lower())
        return f"{owner_local}+{tag}@{owner_domain}"

    def connectors(self, w: Workspace) -> dict:
        return {"email_copy": w.is_owner and self.mailer.enabled, "hubspot": w.is_owner and self.hubspot.enabled,
                "salesforce": w.is_owner and self.salesforce.enabled, "stripe": w.is_owner and self.stripe.enabled,
                "slack": w.is_owner and self.slack.enabled, "google_sheets": w.is_owner and self.sheets.enabled,
                "twilio": w.is_owner and self.twilio.enabled,
                "codes": ("twilio" if self.twilio.enabled else "email" if self.mailer.enabled else False) if w.is_owner else False}
