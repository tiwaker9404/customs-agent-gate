"""Runs every inspector in parallel, fails closed, and records one verdict per action."""

from __future__ import annotations

import hashlib
import logging
import json
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout

from customs.audit import AuditLog
from customs.crm import CRMStore, MemoryCRM
from customs.holds import HoldQueue
from customs.inspectors import Context, Inspector, default_inspectors
from customs.models import Action, Decision, Finding, Verdict
from customs.policy import Policy
from customs.privacy import split_record, split_verdict, subject_id


def _payload_digest(action: Action) -> str:
    """Canonical SHA-256 digest of the action payload for idempotency-key binding."""
    blob = {
        "tool": action.tool,
        "agent_id": action.agent_id,
        "purpose": action.purpose,
        "recipient": action.recipient.email.lower() if action.recipient else None,
        "subject": action.subject,
        "body": action.body,
        "args": action.args,
    }
    return hashlib.sha256(json.dumps(blob, sort_keys=True, default=str).encode()).hexdigest()


class Customs:
    def __init__(
        self,
        policy: Policy | None = None,
        crm: CRMStore | None = None,
        audit: AuditLog | None = None,
        inspectors: list[Inspector] | None = None,
        holds: HoldQueue | None = None,
        accounts=None,
        pool: ThreadPoolExecutor | None = None,
    ) -> None:
        self.policy = policy or Policy()
        self.crm = crm or MemoryCRM()
        self.audit = audit or AuditLog()
        self.inspectors = inspectors if inspectors is not None else default_inspectors()
        self._pool = pool if pool is not None else ThreadPoolExecutor(max_workers=max(4, len(self.inspectors)))
        self.holds = holds or HoldQueue(self.audit.engine, self.audit.tenant)  # the human review queue
        self.on_hold = None  # called with (action, verdict) after an action is held; set by the workspace
        self.accounts = accounts  # the store's system of record, for support actions
        from customs.session import SessionBook
        # counters per agent run, for the Rule of Two and run limits; in the database, so every instance agrees
        self.sessions = SessionBook(self.audit.engine, self.audit.tenant)

    # --- retries: one ruling per idempotency key, kept in the database ----------------------
    def _recall(self, key: str) -> tuple[Verdict, str | None] | None:
        from sqlalchemy import select
        from customs import db
        r = db.rulings
        try:
            with self.audit.engine.connect() as c:
                row = c.execute(select(r.c.verdict, r.c.ran).where(r.c.tenant == self.audit.tenant, r.c.key == key)).first()
        except Exception:
            return None
        if row is None:
            return None
        raw = json.loads(row[0])
        if isinstance(raw, dict) and "verdict" in raw and "payload_sha256" in raw:
            verdict_data, payload_hash = raw["verdict"], raw["payload_sha256"]
        else:
            verdict_data, payload_hash = raw, None
        v = Verdict.model_validate(verdict_data).model_copy(update={"replayed": True, "already_ran": bool(row[1])})
        return v, payload_hash

    def _remember(self, key: str, verdict: Verdict, payload_hash: str) -> None:
        # kept like the audit chain: decisions, payload digest, and redacted reasons; no personal data
        from sqlalchemy import insert
        from customs import db
        try:
            stored = {"verdict": split_verdict(verdict)[0], "payload_sha256": payload_hash}
            with self.audit.engine.begin() as c:
                c.execute(insert(db.rulings).values(tenant=self.audit.tenant, key=key[:200], action_id=verdict.action_id,
                                                    verdict=json.dumps(stored), ran=False))
        except Exception:  # a duplicate key from a concurrent retry: the first ruling stands
            logging.getLogger("customs.gateway").info("ruling for key %s already stored", key[:40])

    def mark_ran(self, action_id: str) -> None:
        """The action cleared under this id was carried out; a retry with the same key won't run it again."""
        from sqlalchemy import update
        from customs import db
        r = db.rulings
        with self.audit.engine.begin() as c:
            c.execute(update(r).where(r.c.tenant == self.audit.tenant, r.c.action_id == action_id).values(ran=True))

    def forget_ruling(self, action_id: str) -> None:
        """A person decided a held action: the next try is ruled afresh, not answered with the old hold."""
        from sqlalchemy import delete
        from customs import db
        r = db.rulings
        with self.audit.engine.begin() as c:
            c.execute(delete(r).where(r.c.tenant == self.audit.tenant, r.c.action_id == action_id))

    def inspect(self, action: Action) -> Verdict:
        key = action.idempotency_key
        payload_hash = _payload_digest(action) if key else None
        if key:
            recalled = self._recall(key)
            if recalled is not None:
                prior, stored_hash = recalled
                if stored_hash is not None and stored_hash != payload_hash:
                    denied = Verdict(
                        action_id=action.id,
                        decision=Decision.DENY,
                        findings=[Finding(inspector="gateway", decision=Decision.DENY,
                                          reason="idempotency key was already used for a different action payload",
                                          details={"rule": "idempotency_mismatch", "prior_action_id": prior.action_id})],
                        policy_version=f"{self.policy.tenant}@{self.policy.version}",
                        latency_ms=0.0,
                    )
                    self.audit.append(f"replay:{action.id}", "deny", {
                        "action_id": prior.action_id, "retry_id": action.id, "decision": "deny",
                        "reason": "idempotency_mismatch"})
                    return denied
                self.audit.append(f"replay:{action.id}", "replayed", {
                    "action_id": prior.action_id, "retry_id": action.id, "decision": prior.decision.value,
                    "already_ran": prior.already_ran})
                return self._sign(action, prior) if not prior.already_ran else prior

        start = time.perf_counter()
        ctx = Context(policy=self.policy, crm=self.crm, accounts=self.accounts)
        timing: dict[str, list[float]] = {}

        def timed(ins):  # when each inspector started and how long it ran, for the "how it ruled" waterfall
            t = time.perf_counter()
            try:
                return ins.inspect(action, ctx)
            finally:
                timing[ins.name] = [round((t - start) * 1000, 3), round((time.perf_counter() - t) * 1000, 3)]

        futures = {i.name: self._pool.submit(timed, i) for i in self.inspectors}
        deadline = start + self.policy.inspector_timeout_s
        findings: list[Finding] = []
        for name, fut in futures.items():
            try:
                findings.extend(fut.result(timeout=max(0.0, deadline - time.perf_counter())))
            except FutureTimeout:
                findings.append(Finding(inspector=name, decision=Decision.HOLD,
                                        reason=f"{name} timed out; failing closed"))
            except Exception as exc:  # an inspector bug must never let an action through
                findings.append(Finding(inspector=name, decision=Decision.HOLD,
                                        reason=f"{name} errored ({type(exc).__name__}); failing closed"))

        # Limits on the run as a whole. The run's row stays locked from check to record, so another instance
        # ruling the next action of the same run waits and then sees this one.
        with self.sessions.guard(action) as run:
            findings.extend(run.check(action, self.policy))
            decision = max((f.decision for f in findings), key=lambda d: d.severity, default=Decision.HOLD)
            if decision == Decision.DENY:  # approvals only matter for something that could go ahead
                findings = [f.model_copy(update={"decision": Decision.CLEAR, "reason": "no approval asked: it was denied"})
                            if f.inspector == "approval" and f.decision == Decision.HOLD else f for f in findings]
            run.record(action, decision)
        shadow = None
        if self.in_shadow(action.agent_id):  # watch only: record the real ruling, let the action through
            shadow, decision = decision, Decision.CLEAR
        verdict = Verdict(
            action_id=action.id,
            decision=decision,
            findings=findings,
            policy_version=f"{self.policy.tenant}@{self.policy.version}",
            latency_ms=round((time.perf_counter() - start) * 1000, 2),
            shadow=shadow,
            timing=dict(timing),
        )
        if decision == Decision.HOLD:
            self.holds.add(action, verdict)
            if self.on_hold is not None:
                try:
                    self.on_hold(action, verdict)
                except Exception:  # an alert must never change a ruling
                    logging.getLogger('customs').warning('an alert must never change a ruling', exc_info=True)
        if decision == Decision.CLEAR and action.tool == "send_email":
            self.crm.record_send(action.agent_id)
        record, personal = split_record(action)
        chain_verdict, full_findings = split_verdict(verdict)
        self.audit.append(action.id, decision.value, {"action": record, "verdict": chain_verdict})
        if personal:
            self.audit.vault_put(record["recipient"]["subject_id"], action.id, {**personal, **full_findings})
        if key and payload_hash is not None:
            self._remember(key, verdict, payload_hash)
        return self._sign(action, verdict)

    def in_shadow(self, agent_id: str) -> bool:
        sh = self.policy.shadow or []
        if self.policy.new_agents == "watch" and self.policy.agents and agent_id not in self.policy.agents:
            return True  # an agent nobody registered yet: watch it rather than break it
        return "*" in sh or agent_id in sh

    @staticmethod
    def _sign(action: Action, verdict: Verdict) -> Verdict:
        """Attach a signed clearance to a clear ruling (kept out of the audit chain: it carries hashes of the
        recipient and text, which the chain never holds)."""
        if verdict.decision != Decision.CLEAR:
            return verdict
        from customs import signing
        try:
            return verdict.model_copy(update={"clearance": signing.clearance(action, verdict)})
        except Exception:  # signing must never change a ruling
            return verdict

    # --- privacy operations ---------------------------------------------------
    def receipt(self, email: str) -> dict:
        """Everything the agents did with one person's data: what, why, on what basis, with what result."""
        sid = subject_id(email)
        contact = self.crm.get_contact(email)
        uses = []
        for e in self.audit.entries_for(sid):
            if "action" not in e["record"]:
                continue  # erasure records
            a, v = e["record"]["action"], e["record"]["verdict"]
            uses.append({
                "when": v["decided_at"], "agent": a["agent_id"], "tool": a["tool"], "purpose": a["purpose"],
                "personal_fields_used": a["recipient"].get("fields_present", []),
                "sources_read": [ev["url"] for ev in a["evidence"]],
                "decision": v["decision"], "reasons": [f["reason"] for f in v["findings"] if f["decision"] != "clear"],
            })
        return {
            "subject_id": sid,
            "consent_on_file": contact.consented_purposes if contact else [],
            "opted_out": bool(contact and contact.opted_out_at),
            "erased": sid in getattr(self.crm, "erased", set()),
            "uses": uses,
        }

    def erase(self, email: str, store=None) -> dict:
        """Right to erasure: delete personal data everywhere, keep only a keyed-hash tombstone."""
        sid = subject_id(email)
        vault_rows = self.audit.vault_erase(sid)
        crm_deleted = self.crm.delete(email) if hasattr(self.crm, "delete") else False
        if hasattr(self.crm, "add_erased"):
            self.crm.add_erased(sid)
        self.holds.remove_for(email)
        deliveries, evidence = store.erase_recipient(email) if store is not None else (0, 0)
        ok, _ = self.audit.verify()
        self.audit.append(f"erase:{sid}", "erasure", {"subject_id": sid, "vault_rows": vault_rows,
                                                      "crm_record": crm_deleted, "deliveries": deliveries,
                                                      "evidence": evidence})
        return {"subject_id": sid, "vault_rows_deleted": vault_rows, "crm_record_deleted": crm_deleted,
                "deliveries_deleted": deliveries, "evidence_deleted": evidence,
                "suppressed": True, "audit_chain_intact": ok}
