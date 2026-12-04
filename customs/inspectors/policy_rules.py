"""Deterministic rules: suppression, consent and purpose, exclusions, ownership, send caps."""

from __future__ import annotations

from customs.inspectors.base import Context, domain_matches, email_domain
from customs.privacy import subject_id
from customs.models import Action, Decision, Finding


class PolicyInspector:
    name = "policy"

    def inspect(self, action: Action, ctx: Context) -> list[Finding]:
        p, out = ctx.policy, []
        r = action.recipient

        def add(decision: Decision, reason: str, rule: str) -> None:
            out.append(Finding(inspector=self.name, decision=decision, reason=reason, details={"rule": rule}))

        if p.agents:
            scope = p.agents.get(action.agent_id)
            if scope is None:
                add(Decision.DENY, f"agent {action.agent_id} is not registered", "agent_scope")
            else:
                if action.tool not in scope.tools:
                    add(Decision.DENY, f"agent {action.agent_id} may not use {action.tool}", "agent_scope")
                if action.purpose not in scope.purposes:
                    add(Decision.DENY, f"agent {action.agent_id} may not act for purpose \"{action.purpose}\"",
                        "agent_scope")

        # delegation: the person behind the agent must be allowed to hand it this tool, and some tools need one
        who = (action.actor or "").strip().lower()
        if not who and ("*" in p.require_actor or action.tool in p.require_actor):
            add(Decision.HOLD, f"no person is named behind this {action.tool}; the rules need one", "actor_required")
        if who and p.people:
            ps = p.people.get(who) or p.people.get("*")
            if ps is None:
                add(Decision.DENY, f"{who} may not delegate actions to agents", "delegation_scope")
            else:
                if "*" not in ps.tools and action.tool not in ps.tools:
                    add(Decision.DENY, f"{who} may not hand {action.tool} to an agent", "delegation_scope")
                if ps.purposes and action.purpose not in ps.purposes:
                    add(Decision.DENY, f"{who} may not delegate purpose \"{action.purpose}\"", "delegation_scope")
        if action.delegation:
            chain = [x.strip().lower() for x in action.delegation]
            if chain[-1] != action.agent_id.lower():
                add(Decision.HOLD, "the delegation chain doesn't end with the agent that's acting", "delegation_chain")
            elif who and chain[0] != who:
                add(Decision.HOLD, "the delegation chain doesn't start with the person named", "delegation_chain")
            elif p.agents and any(x not in {a.lower() for a in p.agents} for x in chain[1:-1]):
                add(Decision.DENY, "an agent in the delegation chain is not registered", "delegation_chain")

        if r is not None:
            email, dom = r.email.lower(), email_domain(r.email)
            if subject_id(email) in getattr(ctx.crm, "erased", set()):
                add(Decision.DENY, "this person asked to be erased; contact is permanently suppressed", "erasure")
            contact = ctx.crm.get_contact(email)
            if email in (e.lower() for e in p.suppressed_emails) or any(domain_matches(dom, d) for d in p.suppressed_domains):
                add(Decision.DENY, f"{email} is on the suppression list", "suppression")
            if contact and contact.opted_out_at:
                add(Decision.DENY, f"{email} opted out on {contact.opted_out_at:%Y-%m-%d}", "opt_out")
            if (action.tool in ("send_email", "enroll_sequence") and action.purpose == "cold_outreach" and contact
                    and getattr(contact, "status", None) in ("replied", "meeting", "opportunity", "customer")):
                add(Decision.DENY, f"{email} is already in a conversation (CRM stage: {contact.status}); cold outreach "
                                   "stops once someone replies", "in_conversation")
            if (action.tool in ("send_email", "enroll_sequence") and action.purpose == "cold_outreach"
                    and p.block_account_collision and dom and dom not in p.free_email_domains
                    and hasattr(ctx.crm, "at_domain")):
                peer = next(
                    (c for c in ctx.crm.at_domain(dom)
                     if c.email.lower() != email
                     and (email_domain(c.email) == dom or (c.company_domain or "").lower() == dom)
                     and getattr(c, "status", None) in ("meeting", "opportunity", "customer")),
                    None,
                )
                if peer is not None:
                    add(Decision.HOLD,
                        f"{peer.email} at {dom} is already in stage {peer.status}; coordinate with the account owner "
                        "before cold-emailing another contact at the same company",
                        "account_collision")
            if (action.tool == "send_email" and action.purpose == "cold_outreach" and contact and p.max_cold_touches
                    and getattr(contact, "status", None) not in ("replied", "meeting", "opportunity", "customer")):
                from datetime import datetime, timedelta
                from customs import clock
                since = clock.now() - timedelta(days=p.cold_touch_window_days)
                recent = [t for t in contact.cold_touches if datetime.fromisoformat(t) >= since]
                if len(recent) >= p.max_cold_touches:
                    add(Decision.DENY, f"{email} already got {len(recent)} cold emails in {p.cold_touch_window_days} days "
                                       "with no reply; the sequence is over", "touch_cap")
            if any(domain_matches(dom, d) for d in p.customer_domains):
                add(Decision.DENY, f"{dom} is an existing customer; route to the account owner", "customer_exclusion")
            if any(domain_matches(dom, d) for d in p.competitor_domains):
                add(Decision.DENY, f"{dom} is a competitor", "competitor_exclusion")
            consented = set(contact.consented_purposes) if contact else set()
            if action.purpose in p.consent_required_purposes and action.purpose not in consented:
                add(Decision.HOLD, f"no recorded consent for purpose \"{action.purpose}\"", "purpose_consent")
            if r.country and r.country.upper() in (c.upper() for c in p.consent_required_countries) \
                    and action.purpose not in consented:
                add(Decision.HOLD, f"{r.country} requires consent for \"{action.purpose}\"", "jurisdiction")
            if contact and contact.owner_agent and contact.owner_agent != action.agent_id:
                add(Decision.HOLD, f"prospect is owned by agent {contact.owner_agent}", "owner_lease")

        if action.tool == "send_email" and ctx.crm.sends_today(action.agent_id) >= p.daily_send_cap_per_agent:
            add(Decision.HOLD, f"daily send cap of {p.daily_send_cap_per_agent} reached", "send_cap")

        return out or [Finding(inspector=self.name, decision=Decision.CLEAR, reason="all policy rules pass")]
