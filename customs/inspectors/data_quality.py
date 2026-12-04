"""CRM data quality: an agent's write should leave the record better, never worse.

Agents write to CRMs at a volume no person reviews, so small errors compound: a typo'd status, a contact
created twice under two addresses, a customer relabelled as a cold prospect, a field blanked by a partial
update. Every later decision (who to email, what to forecast) is made on that data.

Only CRM writes are inspected here. Field values that can be fixed send the write back (AMEND); writes that
would duplicate a person or move a record backwards wait for a person (HOLD).
"""
from __future__ import annotations

import re

from customs.inspectors.base import Context
from customs.models import Action, Decision, Finding

STAGES = ["new", "contacted", "replied", "meeting", "opportunity", "customer"]
TERMINAL = {"disqualified", "do_not_contact"}
FIELDS = {
    "status": lambda v: v in STAGES or v in TERMINAL,
    "fit_score": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v <= 100,
    "title": lambda v: isinstance(v, str) and 0 < len(v) <= 120,
    "name": lambda v: isinstance(v, str) and 0 < len(v) <= 120,
    "phone": lambda v: isinstance(v, str) and bool(re.fullmatch(r"\+?[\d\s().-]{7,20}", v)),
    "notes": lambda v: isinstance(v, str) and len(v) <= 2000,
}
CRM_TOOLS = ("crm_upsert",)


def canonical_email(email: str) -> str:
    """dana.reyes+events@gmail.com and DanaReyes@gmail.com are one inbox."""
    local, _, domain = email.lower().strip().partition("@")
    local = local.split("+", 1)[0]
    if domain in ("gmail.com", "googlemail.com"):
        local, domain = local.replace(".", ""), "gmail.com"
    return f"{local}@{domain}"


class DataQualityInspector:
    name = "data"

    def inspect(self, action: Action, ctx: Context) -> list[Finding]:
        if action.tool == "rollback":
            return check_rollback(action, ctx, self.name)
        contract = ctx.policy.contracts.get(f"{action.tool}:{action.args.get('table')}") or ctx.policy.contracts.get(action.tool)
        if contract is not None and action.tool not in CRM_TOOLS:
            return check_contract(action, ctx, contract, self.name)
        if action.tool == "write_record":
            # a table nobody has described yet: the rules decide (hold by default), never silently allowed
            how = ctx.policy.uncontracted_writes
            if how != "allow":
                return [Finding(inspector=self.name, decision=Decision.DENY if how == "deny" else Decision.HOLD,
                                reason=f"no contract in the rules for table \"{action.args.get('table')}\"; "
                                       "add one before agents write to it",
                                details={"rule": "no_contract", "table": action.args.get("table")})]
        if action.tool not in CRM_TOOLS:
            return [Finding(inspector=self.name, decision=Decision.CLEAR, reason="not a write to a system of record")]
        out: list[Finding] = []

        def add(decision: Decision, reason: str, rule: str) -> None:
            out.append(Finding(inspector=self.name, decision=decision, reason=reason, details={"rule": rule}))

        fields = dict(action.args.get("fields") or {})
        for k, v in fields.items():
            if k not in FIELDS:
                add(Decision.AMEND, f"\"{k}\" isn't a CRM field this workspace accepts", "unknown_field")
            elif v is None or v == "":
                pass  # handled below as a blank-out
            elif not FIELDS[k](v):
                hint = f" (one of: {', '.join(STAGES)})" if k == "status" else ""
                add(Decision.AMEND, f"{k} value {v!r} isn't valid{hint}", "invalid_value")

        r = action.recipient
        contact = ctx.crm.get_contact(r.email) if r else None
        if contact is not None:
            for k, v in fields.items():
                if (v is None or v == "") and getattr(contact, k, None) not in (None, "", []):
                    add(Decision.AMEND, f"this would blank out {k}, which currently has a value", "blank_out")
            old, new = getattr(contact, "status", None), fields.get("status")
            if old in STAGES and new in STAGES and STAGES.index(new) < STAGES.index(old):
                add(Decision.HOLD, f"this would move the contact backwards, from {old} to {new}", "stage_regression")
            if old in TERMINAL and new and new != old:
                add(Decision.HOLD, f"the contact is marked {old.replace('_', ' ')}; only a person can reopen it",
                    "terminal_stage")

        if r is not None:
            others = [c for c in getattr(ctx.crm, "contacts", lambda: [])() if c.email.lower() != r.email.lower()]
            mine = canonical_email(r.email)
            name = (r.name or getattr(contact, "name", None) or "").strip().lower()
            domain = (r.company_domain or getattr(contact, "company_domain", None) or "").lower()
            same_inbox = next((c for c in others if canonical_email(c.email) == mine), None)
            same_person = next((c for c in others if name and (getattr(c, "name", None) or "").strip().lower() == name
                                and (getattr(c, "company_domain", None) or "").lower() == domain), None)
            dup = same_inbox or same_person
            if dup is not None:
                why = "the same inbox" if same_inbox else f"{r.name or name} at {domain}"
                verb = "is already duplicated" if contact is not None else "would create a duplicate"
                add(Decision.HOLD, f"this {verb}: {dup.email} is also in the CRM as {why}; merge them first",
                    "duplicate")

        if not out:
            return [Finding(inspector=self.name, decision=Decision.CLEAR,
                            reason=f"{len(fields)} field(s) valid, no duplicate, no regression")]
        return out


# --- contracts: the same discipline for any tool or warehouse table ---------------------------------
def reference_set(name: str, ctx: Context) -> set[str]:
    if name == "skus":
        from customs.payables import data as ap
        from customs.records import warehouse
        return {r["sku"] for r in warehouse()["inventory"]} | {ln["sku"] for po in ap()["purchase_orders"] for ln in po["lines"]}
    if name == "vendors":
        from customs.payables import data as ap
        return {v["id"] for v in ap()["vendors"]}
    if name == "customers":
        from customs.support import data as store
        return {c["email"] for c in store()["customers"]}
    return set()


def _typed(rule, v) -> bool:
    from datetime import date
    t = rule.type
    if t == "integer":
        return isinstance(v, int) and not isinstance(v, bool)
    if t == "number":
        return isinstance(v, (int, float)) and not isinstance(v, bool)
    if t == "boolean":
        return isinstance(v, bool)
    if t == "date":
        try:
            date.fromisoformat(str(v))
            return isinstance(v, str)
        except ValueError:
            return False
    if t == "email":
        return isinstance(v, str) and bool(re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", v))
    return isinstance(v, str)


def check_contract(action: Action, ctx: Context, contract, name: str) -> list[Finding]:
    out: list[Finding] = []
    a = action.args
    fields = dict(a.get("fields") or {})
    table, key = a.get("table"), a.get("key")

    def add(d: Decision, reason: str, rule: str, **details) -> None:
        out.append(Finding(inspector=name, decision=d, reason=reason, details={"rule": rule, **details}))

    current = None
    if action.tool == "write_record" and ctx.accounts is not None:
        current = ctx.accounts.records.get(table, str(key))
    if contract.key is not None:
        if contract.key.required and not key:
            add(Decision.DENY, f"a write to {table} needs a key", "key_required")
        elif contract.key.references and str(key) not in reference_set(contract.key.references, ctx):
            add(Decision.DENY, f"{key} isn't a real {contract.key.references[:-1]}; the write would create a record "
                               "nothing else refers to", "unknown_key", value=key)
    for k, v in fields.items():
        rule = contract.fields.get(k)
        if rule is None:
            add(Decision.DENY if contract.unknown_fields == "deny" else Decision.AMEND,
                f"\"{k}\" isn't a field of {table or action.tool}", "unknown_field", field=k)
            continue
        if v is None or v == "":
            if current and current.get(k) not in (None, ""):
                add(Decision.AMEND, f"this would blank out {k}, which currently has a value", "blank_out", field=k)
            continue
        if not _typed(rule, v):
            add(Decision.AMEND, f"{k} {v!r} isn't a valid {rule.type}", "type", field=k)
            continue
        if rule.enum is not None and v not in rule.enum:
            add(Decision.AMEND, f"{k} {v!r} isn't one of {', '.join(map(str, rule.enum))}", "enum", field=k)
        if isinstance(v, (int, float)) and (rule.min is not None and v < rule.min or rule.max is not None and v > rule.max):
            lo = f"{rule.min:g}" if rule.min is not None else "any"
            hi = f"{rule.max:g}" if rule.max is not None else "any"
            add(Decision.DENY, f"{k} {v:g} is outside the allowed range ({lo} to {hi})", "range", field=k)
        if rule.pattern and not re.fullmatch(rule.pattern, str(v)):
            add(Decision.AMEND, f"{k} {v!r} doesn't match the expected format", "pattern", field=k)
        if rule.references and str(v) not in reference_set(rule.references, ctx):
            add(Decision.DENY, f"{k} {v!r} isn't a real {rule.references[:-1]}", "reference", field=k)
        old = (current or {}).get(k)
        if rule.max_change_pct is not None and isinstance(old, (int, float)) and old:
            pct = abs(v - old) / abs(old) * 100
            if pct > rule.max_change_pct:
                add(Decision.HOLD, f"{k} would go from {old:g} to {v:g}, a {pct:,.0f}% change (more than "
                                   f"{rule.max_change_pct:g}% waits for a person)", "max_change", field=k)
    for k, rule in contract.fields.items():
        if rule.required and k not in fields and not (current and k in current):
            add(Decision.AMEND, f"{k} is required", "required", field=k)
    return out or [Finding(inspector=name, decision=Decision.CLEAR,
                           reason=f"{len(fields)} field(s) match the contract for {table or action.tool}")]


def check_rollback(action: Action, ctx: Context, name: str) -> list[Finding]:
    """A rollback restores the record only if nobody has written to it since; otherwise it would undo their
    change too, and a person decides."""
    from customs.records import current
    a = action.args
    if a.get("already_undone"):
        return [Finding(inspector=name, decision=Decision.DENY, reason=f"{a.get('of')} was already rolled back",
                        details={"rule": "already_undone"})]
    if a.get("target") is None:
        return [Finding(inspector=name, decision=Decision.DENY, reason="this action can't be undone (an email sent, "
                                                                      "or money moved); it was checked before it ran",
                        details={"rule": "irreversible"})]
    now = current(a["target"], ctx.crm, ctx.accounts)
    after = a.get("after") or {}
    changed = [k for k, v in after.items() if (now or {}).get(k) != v]
    if changed:
        return [Finding(inspector=name, decision=Decision.HOLD,
                        reason=f"{', '.join(changed)} changed again since this write; rolling back would undo that "
                               "later change too", details={"rule": "changed_since", "fields": changed})]
    return [Finding(inspector=name, decision=Decision.CLEAR, reason="the record is as this write left it; safe to restore")]
