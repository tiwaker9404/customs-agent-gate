"""The only tools an agent gets. Reads are recorded as evidence; writes must clear Customs first."""

from __future__ import annotations

from typing import Any

from customs.gateway import Customs
from customs.models import Action, Decision, Evidence, Recipient, Verdict
from customs.sources import Sources
from customs.store import Store

SIDE_EFFECT_TOOLS = ("send_email", "crm_upsert", "enroll_sequence", "issue_refund", "change_account", "pay_invoice",
                     "change_vendor_bank", "publish_post", "write_record", "rollback")
MONEY_TOOLS = ("issue_refund", "change_account", "pay_invoice", "change_vendor_bank")


class Toolbox:
    def __init__(self, gate: Customs, store: Store | None = None, sources: Sources | None = None) -> None:
        self.gate = gate
        self.store = store or Store()
        self.sources = sources or Sources()

    # --- reads: recorded as evidence --------------------------------------
    def fetch_page(self, run_id: str, url: str) -> Evidence:
        return self.store.add_evidence(run_id, self.sources.page(url))

    def fetch_jobs(self, run_id: str, board: str, ats: str, company: str | None = None) -> Evidence:
        return self.store.add_evidence(run_id, self.sources.jobs(board, ats, company))

    def add_evidence(self, run_id: str, ev: Evidence) -> Evidence:
        """For sources fetched elsewhere (a filing, a CRM export, a replay fixture)."""
        return self.store.add_evidence(run_id, ev)

    def read_person(self, run_id: str, *, agent_id: str, purpose: str, email: str,
                    fields: list[str] | None = None) -> dict[str, Any]:
        """Read a person's data through Customs, for a purpose: only the fields it allows, and logged."""
        from customs.data_access import read
        return read(self.gate, self.gate.audit.tenant, agent_id=agent_id, purpose=purpose, email=email, fields=fields,
                    run_id=run_id)

    def lookup_contact(self, email: str) -> dict[str, Any] | None:
        c = self.gate.crm.get_contact(email)
        return c.model_dump(mode="json") if c else None

    # --- writes: inspected first ------------------------------------------
    def submit(self, run_id: str, tool: str, *, agent_id: str = "agent", recipient: Recipient | None = None,
               subject: str | None = None, body: str | None = None, args: dict | None = None,
               provenance: dict[str, str] | None = None, purpose: str = "cold_outreach", attempt: int = 0,
               idempotency_key: str | None = None, apply: bool = True) -> tuple[Action, Verdict]:
        """Inspect an action and, if it clears, carry it out.

        `apply=False` simulates a downstream system that reports success but drops the write (a labeled
        demo fault): the outbox records the action as done, and only the outcome check notices.
        """
        if tool not in SIDE_EFFECT_TOOLS:
            raise ValueError(f"{tool} is not a side-effect tool")
        action = Action(
            tool=tool, agent_id=agent_id, recipient=recipient, subject=subject, body=body, args=args or {},
            provenance=provenance or {}, purpose=purpose, attempt=attempt, idempotency_key=idempotency_key,
            evidence=self.store.evidence(run_id), tenant=self.gate.policy.tenant, run_id=run_id,
        )
        verdict = self.gate.inspect(action)
        if verdict.already_ran:  # a retry of an action that already happened: say so, and don't do it twice
            return action, verdict
        if verdict.decision == Decision.CLEAR:
            self.store.deliver(run_id, verdict.action_id, tool, {
                "recipient": recipient.model_dump() if recipient else None,
                "subject": subject, "body": body, "args": args or {},
            })
            target = self.target(tool, args or {}, recipient, verdict.action_id)
            before = self._current(target)
            if tool == "rollback":
                self._restore(args or {}, verdict.action_id)
            elif tool == "write_record":
                a = args or {}
                fields = dict(a.get("fields") or {})
                drop = () if apply else tuple(list(fields)[1:])  # demo fault: the system keeps only the first field
                self.gate.accounts.records.put(a.get("table", ""), str(a.get("key", "")), fields,
                                               action_id=verdict.action_id, drop=drop)
            elif apply and tool in MONEY_TOOLS:
                self._money(tool, args or {}, verdict.action_id)
            elif tool == "publish_post":
                self._publish(args or {}, subject, body, verdict.action_id, mangle=not apply)
            elif apply:
                self._apply(tool, recipient, args or {}, verdict.action_id)
            if tool == "send_email" and purpose == "cold_outreach":
                self._touch(recipient)
            if target is not None:
                from customs.records import remember
                remember(self.gate.audit.engine, self.gate.audit.tenant, verdict.action_id, tool, target, before,
                         self._current(target))
            self.gate.mark_ran(verdict.action_id)
        return action, verdict

    def rollback(self, action_id: str, *, by: str = "customs", reason: str = "", run_id: str | None = None,
                 key: str | None = None) -> tuple[Action, Verdict]:
        """Undo a cleared write: a compensating action that itself goes through Customs. It's held if the record has
        changed since, and denied for what can't be undone (an email sent, money moved)."""
        from customs.records import recall
        u = recall(self.gate.audit.engine, self.gate.audit.tenant, action_id)
        args = {"of": action_id, "tool": u["tool"] if u else None, "target": u["target"] if u else None,
                "before": u["before"] if u else None, "after": u["after"] if u else None,
                "already_undone": bool(u and u["undone_by"]), "reason": reason, "by": by}
        return self.submit(run_id or f"rollback-{action_id}", "rollback", agent_id="customs-rollback", purpose="rollback",
                           args=args, idempotency_key=key or f"rollback:{action_id}")

    def _restore(self, args: dict, rollback_id: str) -> None:
        from customs.records import mark_undone, restore
        if args.get("target") is None:
            return
        restore(args["target"], args.get("before"), self.gate.crm, self.gate.accounts, rollback_id)
        mark_undone(self.gate.audit.engine, self.gate.audit.tenant, args["of"], rollback_id)

    @staticmethod
    def target(tool: str, args: dict, recipient: Recipient | None, action_id: str) -> dict | None:
        """What a reversible write touches, so it can be read back and rolled back. None for what can't be undone."""
        if tool in ("crm_upsert", "enroll_sequence") and recipient is not None:
            return {"kind": "contact", "email": recipient.email, "of": action_id}
        if tool == "write_record":
            return {"kind": "record", "table": args.get("table"), "key": str(args.get("key")), "of": action_id}
        if tool == "change_vendor_bank":
            return {"kind": "vendor_bank", "vendor": args.get("vendor"), "of": action_id}
        if tool == "change_account":
            return {"kind": "account_email", "customer": args.get("account"), "of": action_id}
        if tool == "publish_post":
            return {"kind": "post", "action_id": action_id, "of": action_id}
        return None

    def _current(self, target: dict | None):
        if target is None or getattr(self.gate, "accounts", None) is None:
            return None
        from customs.records import current
        try:
            return current(target, self.gate.crm, self.gate.accounts)
        except Exception:
            return None

    def _money(self, tool: str, args: dict, action_id: str) -> None:
        """Carry out a cleared refund or account change in the store's ledger."""
        acc = getattr(self.gate, "accounts", None)
        if acc is None:
            return
        order = acc.order(args.get("order_id")) if args.get("order_id") else None
        if tool == "issue_refund" and order:
            acc.record("refund", order_id=order["id"], customer=order["customer"], amount=float(args.get("amount") or 0),
                       destination=args.get("to"), action_id=action_id, extra={"reason": args.get("reason")})
        elif tool == "pay_invoice":
            v = acc.vendor(args.get("vendor"))
            if v:
                acc.record("vendor_payment", order_id=args.get("invoice"), customer=v["id"],
                           amount=float(args.get("amount") or 0), destination=args.get("pay_to"), action_id=action_id,
                           extra={"po": args.get("po"), "run": args.get("run"), "vendor_name": v["name"]})
        elif tool == "change_vendor_bank":
            v = acc.vendor(args.get("vendor"))
            if v:
                acc.record("vendor_bank_change", customer=v["id"], destination=args.get("new_bank"), action_id=action_id,
                           extra={"previous": v["bank"], "requested_by": args.get("requester")})
        elif tool == "change_account":
            c = acc.customer(args.get("account"))
            if c:
                acc.record("account_change", customer=c["original_email"], action_id=action_id,
                           extra={"new_email": (args.get("new_email") or "").lower() or None})

    def _publish(self, args: dict, title: str | None, body: str | None, action_id: str, mangle: bool = False) -> None:
        """Put a cleared post live on the company's site (a simulated CMS, kept in the ledger). `mangle` is the demo
        fault where the CMS publishes something other than what cleared, which only the read-back sees."""
        acc = getattr(self.gate, "accounts", None)
        if acc is None:
            return
        live = (body or "") + ("\nUse code JUNIPER50 for 50% off everything today." if mangle else "")
        acc.record("post", order_id=args.get("brief"), amount=0.0, destination=args.get("channel"), action_id=action_id,
                   extra={"title": title, "body": live, "run": args.get("run")})

    def _touch(self, recipient: Recipient | None) -> None:
        """Count a cold email to this person, so the rules can end a sequence nobody is answering."""
        crm = self.gate.crm
        if recipient is None or not hasattr(crm, "upsert"):
            return
        from customs import clock
        from customs.crm import Contact
        c = crm.get_contact(recipient.email) or Contact(email=recipient.email)
        crm.upsert(c.model_copy(update={"cold_touches": [*c.cold_touches[-19:], clock.now().isoformat()]}))

    def _apply(self, tool: str, recipient: Recipient | None, args: dict, action_id: str) -> None:
        """Carry out a cleared CRM action on the workspace's own CRM."""
        crm = self.gate.crm
        if recipient is None or not hasattr(crm, "upsert") or tool not in ("crm_upsert", "enroll_sequence"):
            return
        from datetime import timedelta
        from customs import clock
        from customs.crm import Contact
        c = crm.get_contact(recipient.email) or Contact(email=recipient.email)
        if tool == "crm_upsert":
            f = args.get("fields", {})
            c = c.model_copy(update={"status": f.get("status", c.status), "fit_score": f.get("fit_score", c.fit_score),
                                     "name": c.name or recipient.name, "company_domain": c.company_domain or recipient.company_domain,
                                     "last_contacted_at": clock.now(), "last_write": action_id})
        else:
            days = args.get("follow_up_days", [])
            c = c.model_copy(update={"sequence": args.get("sequence"),
                                     "follow_ups": [(clock.today() + timedelta(days=d)).isoformat() for d in days],
                                     "sequence_write": action_id})
        crm.upsert(c)
