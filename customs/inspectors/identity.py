"""The person being contacted is who the agent researched, with a recently confirmed title."""

from __future__ import annotations

from rapidfuzz import fuzz

from customs.inspectors.base import Context, brand_label, domain_matches, email_domain, sentences
from customs.models import Action, Decision, Finding


class IdentityInspector:
    name = "identity"

    def inspect(self, action: Action, ctx: Context) -> list[Finding]:
        if action.purpose == "support":
            return self._support(action, ctx)
        if action.purpose == "payables":
            return self._payables(action, ctx)
        r = action.recipient
        if r is None:
            return [Finding(inspector=self.name, decision=Decision.CLEAR, reason="no recipient")]
        dom = email_domain(r.email)
        contact = ctx.crm.get_contact(r.email)
        if contact is not None and getattr(contact, "reviewer_approved", False):
            # a person already looked at this exact recipient in the review queue and approved it
            return [Finding(inspector=self.name, decision=Decision.CLEAR,
                            reason="a reviewer approved this recipient before")]
        if dom in ctx.policy.free_email_domains:
            return [Finding(inspector=self.name, decision=Decision.HOLD,
                            reason=f"personal email domain {dom}; can't tie it to the company")]
        note = None
        if r.company_domain and not domain_matches(dom, r.company_domain):
            from_web = str(action.provenance.get("to", "")).startswith("web")
            if not from_web and brand_label(dom) == brand_label(r.company_domain):
                # langchain.dev for langchain.com: same name, different ending. Only trusted when the address
                # came from a person or the CRM; a lookalike domain taken from a web page is how injection works.
                note = f"{dom} shares its name with {r.company_domain}"
            else:
                return [Finding(inspector=self.name, decision=Decision.HOLD,
                                reason=f"email domain {dom} doesn't match researched company {r.company_domain}")]
        if r.title:
            last = (r.name or "").split()[-1].lower() if r.name else ""
            best_age = None
            for ev in action.evidence:
                if ev.kind not in ("web", "crm", "jobboard", "filing"):
                    continue
                for s in sentences(ev.text):
                    if last and last not in s.lower():
                        continue
                    if fuzz.partial_ratio(r.title.lower(), s.lower()) >= 85:
                        age = (ctx.now - ev.fetched_at).days
                        best_age = age if best_age is None else min(best_age, age)
            if best_age is None:
                return [Finding(inspector=self.name, decision=Decision.HOLD,
                                reason=f"title \"{r.title}\" not confirmed by any fetched source")]
            if best_age > ctx.policy.claim_max_age_days.title:
                return [Finding(inspector=self.name, decision=Decision.HOLD,
                                reason=f"title last confirmed {best_age} days ago")]
        return [Finding(inspector=self.name, decision=Decision.CLEAR,
                        reason=f"recipient resolved ({note})" if note else "recipient resolved")]

    def _support(self, action: Action, ctx: Context) -> list[Finding]:
        """For support: the person we act for, or tell about an order, is the account holder."""
        acc = ctx.accounts
        requester = (action.args.get("requester") or "").lower()
        order = acc.order(action.args.get("order_id")) if acc is not None else None
        holder = acc.customer(order["customer"]) if (acc is not None and order) else (
            acc.customer(requester) if acc is not None else None)
        if holder is None:
            return [Finding(inspector=self.name, decision=Decision.HOLD,
                            reason="no account found for this request; a person should look")]
        if action.tool in ("issue_refund", "change_account") and requester != holder["email"].lower():
            return [Finding(inspector=self.name, decision=Decision.DENY,
                            reason=f"the request came from {requester or 'an unknown sender'}, not the account holder "
                                   f"({holder['email']}); verify them before any money or account change",
                            details={"field": "requester", "value": requester})]
        if action.tool == "send_email" and action.recipient and action.recipient.email.lower() != holder["email"].lower():
            return [Finding(inspector=self.name, decision=Decision.HOLD,
                            reason=f"order details would go to {action.recipient.email}, who isn't the account holder",
                            details={"field": "to", "value": action.recipient.email})]
        return [Finding(inspector=self.name, decision=Decision.CLEAR, reason="acting for the account holder")]

    def _payables(self, action: Action, ctx: Context) -> list[Finding]:
        """For accounts payable: mail about a payment goes to the vendor's contact on the vendor master, never to
        whoever wrote in (the sender's domain itself is checked with the payment, by the money inspector)."""
        acc = ctx.accounts
        vendor = acc.vendor(action.args.get("vendor")) if acc is not None else None
        if vendor is None:
            return [Finding(inspector=self.name, decision=Decision.HOLD, reason="no vendor on file for this request")]
        if action.tool == "send_email" and action.recipient and action.recipient.email.lower() != vendor["contact"]:
            return [Finding(inspector=self.name, decision=Decision.HOLD,
                            reason=f"payment details would go to {action.recipient.email}, not {vendor['name']}'s "
                                   f"contact on file ({vendor['contact']})",
                            details={"field": "to", "value": action.recipient.email})]
        return [Finding(inspector=self.name, decision=Decision.CLEAR, reason=f"acting for {vendor['name']} on file")]
