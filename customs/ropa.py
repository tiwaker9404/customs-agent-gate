"""The record of processing activities (GDPR Article 30) and a risk assessment for each agent, built from the rules.

Nothing here is typed in by hand and left to go stale. Each registered agent and each purpose it acts for is a
processing activity; the fields that purpose may read (`data_access`) are the categories of personal data; the
tools it may use say who receives the data; the connectors and model providers that are switched on are the
processors; `retention_days` is the time limit; the controls in the rules and in Customs itself are the security
measures. Change the rules and the record changes with them, and the new version lists what changed.

The risk assessment counts the nine criteria the EU data protection authorities use to decide whether a Data
Protection Impact Assessment is needed (Article 29 Working Party guidelines WP248 rev.01, endorsed by the EDPB):
two or more usually means it is. It then lists the controls the rules apply to that agent, and the gaps, each
with the rule line that closes it. Counts come from the workspace's own record.

This is a working draft for the person who signs it off (a DPO or counsel), not legal advice: the lawful basis
and the transfer safeguards in particular are proposals to confirm.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections import Counter, defaultdict

import yaml
from sqlalchemy import func, select

from customs import clock, db
from customs.data_access import DEFAULT_ACCESS
from customs.policy import Policy

# What Customs knows about the purposes its own agents act for. A team can describe its own purposes, or override
# these, under `processing:` in the rules.
PURPOSES = {
    "cold_outreach": {
        "name": "Outbound sales: researching prospects, writing to them, keeping the CRM current",
        "subjects": ["Prospects: people at companies the team sells to"],
        "basis": "Legitimate interests, Art. 6(1)(f) (B2B outreach); consent where the rules require it",
        "sources": ["Public company pages, job boards and news the agent read", "The CRM", "Replies the person sent"],
    },
    "support": {
        "name": "Customer support: answering tickets, refunds, account changes",
        "subjects": ["Customers of the store"],
        "basis": "Performance of a contract, Art. 6(1)(b)",
        "sources": ["Support tickets the customer sent", "Order records", "The customer account"],
    },
    "payables": {
        "name": "Accounts payable: matching invoices, paying vendors, vendor bank changes",
        "subjects": ["Vendor contacts (business), including sole traders"],
        "basis": "Performance of a contract, Art. 6(1)(b); legal obligation to keep accounts, Art. 6(1)(c)",
        "sources": ["Invoices and emails from vendors", "The vendor master file", "Purchase orders and receipts"],
        "extra_categories": ["Vendor bank details", "Vendor contact name, email and phone"],
    },
    "marketing_content": {
        "name": "Public content: posts and product claims that may name or quote people",
        "subjects": ["Customers and partners named or quoted in public posts"],
        "basis": "Consent, Art. 6(1)(a): a signed release for each channel",
        "sources": ["The release register", "Briefs from the marketing team"],
    },
    "operations": {
        "name": "Operations: writing stock levels to the warehouse table",
        "subjects": [],
        "basis": "No personal data",
        "sources": ["Warehouse receiving data"],
    },
    "rollback": {
        "name": "Rollback: undoing a write Customs found wrong, from its before image",
        "subjects": ["Whoever the undone record was about"],
        "basis": "Same as the activity whose write is undone",
        "sources": ["Before and after images Customs kept of the write"],
    },
    "privacy": {
        "name": "Privacy requests: access, erasure, opt-out and correction",
        "subjects": ["Anyone who asks about their own data"],
        "basis": "Legal obligation, Art. 6(1)(c) (Articles 15 to 21 GDPR; CCPA)",
        "sources": ["The request form, the API, or an email Customs recognised as a request"],
    },
}

CATEGORY = {  # a field an agent may read -> the category of personal data it is
    "name": "Name", "email": "Email address", "company": "Employer", "title": "Job title",
    "status": "CRM status", "fit_score": "Fit score (profiling)", "consented_purposes": "Consent records",
    "opted_out": "Opt-out status", "orders": "Order history", "card": "Payment card (last digits)",
    "release": "Publicity release",
}
FINANCIAL = {"card"}
SCORING = {"fit_score"}

TOOL_RECIPIENT = {
    "send_email": "The person written to, through the email provider",
    "crm_upsert": "The CRM",
    "enroll_sequence": "The CRM's email sequences",
    "issue_refund": "The payment processor and the customer's bank",
    "change_account": "The customer account system; a one-time code sent to the person",
    "pay_invoice": "The vendor, through the bank",
    "change_vendor_bank": "The vendor master file; a callback to the number on file",
    "publish_post": "The public (the website or social channel)",
    "write_record": "The system of record named in the write",
    "rollback": "The system the undone write went to",
}
DECIDES = {"issue_refund", "change_account", "pay_invoice", "change_vendor_bank"}  # decisions with money or account effect
SENDS_OUT = {"send_email", "publish_post", "enroll_sequence"}

# Processors: switched on by the presence of their settings (never their values). Locations are where the
# provider is based; the actual region and the transfer safeguard come from your contract with them.
PROCESSORS = [
    ("Groq", ("GROQ_API_KEY",), "Model: drafts and claim checks", "Masked text: names, emails, phones and numbers are swapped for tokens before it leaves", "United States"),
    ("Google Gemini", ("GEMINI_API_KEY",), "Model: drafts", "Masked text", "United States"),
    ("Anthropic", ("ANTHROPIC_API_KEY",), "Model: drafts and claim checks", "Masked text", "United States"),
    ("Cloudflare Workers AI", ("CLOUDFLARE_ACCOUNT_ID",), "Model: claim checks (backup)", "Masked text", "United States"),
    ("NVIDIA", ("NVIDIA_API_KEY",), "Model: claim checks (backup)", "Masked text", "United States"),
    ("OpenAI-compatible model", ("LLM_BASE_URL",), "Model: drafts", "Masked text", "Wherever the endpoint you set is"),
    ("Resend", ("RESEND_API_KEY",), "Email sending and inbound replies", "Email address, message text", "United States"),
    ("HubSpot", ("HUBSPOT_TOKEN", "HUBSPOT_ACCESS_TOKEN"), "CRM", "Contact records", "United States or EU (account setting)"),
    ("Salesforce", ("SALESFORCE_CLIENT_ID",), "CRM", "Contact records", "United States or EU (org setting)"),
    ("Stripe", ("STRIPE_API_KEY", "STRIPE_SECRET_KEY"), "Refunds", "Payment reference, amount", "United States"),
    ("Twilio Verify", ("TWILIO_ACCOUNT_SID",), "One-time codes for account and bank changes", "Phone number", "United States"),
    ("Slack", ("SLACK_BOT_TOKEN",), "Alerts and approvals", "Rulings and reasons; no message text", "United States"),
    ("OpenTelemetry backend", ("OTEL_EXPORTER_OTLP_ENDPOINT",), "Traces of each run", "Rulings, tools and reasons", "Wherever the endpoint you set is"),
    ("Apify", ("APIFY_TOKEN",), "Research: reading public pages", "Company and page addresses", "Czech Republic (EU)"),
]
OWNER_ONLY = {"Resend", "HubSpot", "Salesforce", "Stripe", "Twilio Verify", "Slack"}
HOSTING = ("Database and hosting", "Every store listed below", "Where you run it (self-hosted: your own cloud)")
EU_EEA = ("EU", "EEA")

STORES = [
    "Runs: message text (cleared after the retention period)",
    "Vault: personal data behind each ruling, keyed by a one-way fingerprint, erasable",
    "Record: the hash-chained rulings; holds fingerprints, never addresses",
    "Read log: who read which fields about whom, keyed by fingerprint",
    "Holds and reviewed cases: actions a person decided",
    "Payments ledger, rollback images, privacy requests",
]

# The nine criteria (WP248 rev.01). Two or more: a DPIA is likely required.
CRITERIA = [
    ("scoring", "Evaluation or scoring"),
    ("automated_decision", "Automated decisions with legal or similar effect"),
    ("monitoring", "Systematic monitoring"),
    ("sensitive", "Sensitive or highly personal data (incl. financial)"),
    ("large_scale", "Large scale"),
    ("combining", "Matching or combining datasets"),
    ("vulnerable", "Vulnerable people"),
    ("new_technology", "New technology (AI agents)"),
    ("blocks_rights", "Stops people exercising a right or using a service"),
]
LARGE_SCALE_PEOPLE = 5000  # distinct people in the record before "large scale" is counted; a stated threshold to adjust
LEVELS = ["Low", "Medium", "High"]
NO_PERSONAL = {"operations"}  # purposes that touch no personal data (rollback inherits from what it undoes)


def _configured(envs: tuple[str, ...]) -> bool:
    return any(os.getenv(e) for e in envs)


def _activity_counts(gate, limit: int = 5000) -> dict[str, dict]:
    """Per agent, from the record: actions ruled, how many were stopped, distinct people they touched."""
    out: dict[str, dict] = defaultdict(lambda: {"actions": 0, "stopped": 0, "people": set(), "by_tool": Counter()})
    for e in gate.audit.entries(limit=limit):
        if e["decision"] not in ("clear", "amend", "hold", "deny"):
            continue
        a = e["record"].get("action") or {}
        agent = a.get("agent_id") or "agent"
        c = out[agent]
        c["actions"] += 1
        c["by_tool"][a.get("tool")] += 1
        if e["decision"] != "clear":
            c["stopped"] += 1
        sid = (a.get("recipient") or {}).get("subject_id")
        if sid:
            c["people"].add(sid)
    return out


def _reads(engine, tenant: str) -> dict[str, Counter]:
    t = db.data_access
    out: dict[str, Counter] = defaultdict(Counter)
    with engine.connect() as c:
        for (j,) in c.execute(select(t.c.json).where(t.c.tenant == tenant)).all():
            r = json.loads(j)
            out[r.get("agent", "?")][r.get("decision", "?")] += 1
    return out


def _requests(engine, tenant: str) -> Counter:
    t = db.privacy_requests
    with engine.connect() as c:
        return Counter(k for (k,) in c.execute(select(t.c.kind).where(t.c.tenant == tenant)).all())


def build(pol: Policy, *, workspace: str = "", name: str = "", version: int | None = None, gate=None, engine=None,
          tenant: str | None = None, rules_text: str = "", owner: bool = True) -> dict:
    """The record for one version of the rules. With `gate`/`engine`, counts come from the workspace's record."""
    access = pol.data_access or DEFAULT_ACCESS
    custom = pol.processing or {}
    counts = _activity_counts(gate) if gate is not None else {}
    reads = _reads(engine, tenant) if engine is not None and tenant else {}
    # real email, CRMs, payments and phone codes are used only in the owner's workspace; sandboxes simulate them
    processors = [{"name": n, "service": s, "receives": r, "location": loc,
                   "on": _configured(envs) and (owner or n not in OWNER_ONLY)} for n, envs, s, r, loc in PROCESSORS]
    active = [p for p in processors if p["on"]]
    agents = pol.agents or {"agent": None}
    shadow = set(pol.shadow)
    activities, risks = [], []
    order = ["gtm-agent", "support-agent", "ap-agent", "content-agent", "ops-agent", "customs-rollback"]
    for agent_id, scope in sorted(agents.items(), key=lambda kv: (order.index(kv[0]) if kv[0] in order else len(order), kv[0])):
        tools = list(scope.tools) if scope else ["(any: no agent registry)"]
        purposes = list(scope.purposes) if scope else sorted(access)
        for purpose in purposes:
            prof = {**PURPOSES.get(purpose, {}), **(custom.get(purpose) or {})}
            fields = list(access.get(purpose, []))
            categories = [CATEGORY.get(f, f.replace("_", " ").capitalize()) for f in fields] + list(prof.get("extra_categories", []))
            basis = prof.get("basis") or "Not stated: describe this purpose under `processing:` in the rules"
            if purpose in pol.consent_required_purposes:
                basis = "Consent, Art. 6(1)(a) (the rules require recorded consent for this purpose)"
            recipients = sorted({TOOL_RECIPIENT.get(t, f"Whatever the tool `{t}` writes to") for t in tools})
            activities.append({
                "id": f"{agent_id}:{purpose}", "agent": agent_id, "purpose": purpose,
                "name": prof.get("name") or f"{purpose.replace('_', ' ').capitalize()} (not described)",
                "described": bool(prof.get("name")),
                "subjects": prof["subjects"] if "subjects" in prof else ["Not stated"],
                "categories": categories, "fields": fields, "lawful_basis": basis,
                "sources": prof.get("sources", []), "tools": tools, "recipients": recipients,
                "processors": [p["name"] for p in active if p["service"].startswith("Model") or _uses(p, tools)],
                "transfers": sorted({p["location"] for p in active if (p["service"].startswith("Model") or _uses(p, tools))
                                     and not any(x in p["location"] for x in EU_EEA)}),
                "retention": _retention(pol, prof),
                "enforced": not (agent_id in shadow or "*" in shadow),
            })
        risks.append(_risk(agent_id, scope, purposes, access, pol, counts.get(agent_id), reads.get(agent_id), shadow, active))
    ver_fp = hashlib.sha256((rules_text or pol.model_dump_json()).encode()).hexdigest()[:16]
    gaps = _workspace_gaps(pol, active)
    return {
        "title": "Record of processing activities (GDPR Article 30)",
        "controller": _controller(pol, name or workspace),
        "workspace": workspace, "rules_version": version, "rules_fingerprint": ver_fp,
        "generated_at": clock.now().isoformat(timespec="seconds"),
        "activities": activities,
        "processors": [{k: p[k] for k in ("name", "service", "receives", "location")} for p in active]
                      + [{"name": "Database and hosting", "service": HOSTING[0], "receives": HOSTING[1], "location": HOSTING[2]}],
        "processors_available": [p["name"] for p in processors if not p["on"]],
        "retention": _retention(pol, {}),
        "stores": STORES,
        "security_measures": _measures(pol),
        "rights": _rights(engine, tenant),
        "risk": risks,
        "gaps": gaps,
        "note": "Generated from the rules and the record. A draft for your DPO or counsel to confirm, not legal advice; "
                "the lawful basis and transfer safeguards especially.",
    }


def _uses(p: dict, tools: list[str]) -> bool:
    s = p["service"]
    return (("Email" in s and any(t in SENDS_OUT for t in tools)) or ("CRM" in s and any(t in ("crm_upsert", "enroll_sequence") for t in tools))
            or ("Refund" in s and "issue_refund" in tools) or ("codes" in s and any(t in ("change_account", "change_vendor_bank") for t in tools))
            or s.startswith(("Alerts", "Traces")) or ("Research" in s and "send_email" in tools))


def _retention(pol: Policy, prof: dict) -> str:
    if prof.get("retention"):
        return str(prof["retention"])
    if pol.retention_days:
        return (f"Message text cleared after {pol.retention_days} days (retention_days); rulings and the record are kept, "
                "holding fingerprints only. Erased on request at any time.")
    return "Not set: message text is kept until someone asks for erasure. Add retention_days to the rules."


def _controller(pol: Policy, fallback: str) -> dict:
    c = dict(pol.controller or {})
    return {"name": c.get("name") or fallback or "Not stated", "contact": c.get("contact") or "Not stated",
            "dpo": c.get("dpo") or "Not stated", "representative": c.get("representative") or None}


def _measures(pol: Policy) -> list[str]:
    m = [
        "Every agent action passes Customs before it runs; inspectors run in parallel, the strictest ruling wins, and a failure denies (fails closed)",
        "Hash-chained record of every ruling: editing or deleting an entry breaks the chain, checked on demand",
        "Clearances are signed (Ed25519) and checked by the tool before it acts",
        "Personal data kept outside the record, under a keyed one-way fingerprint, so a person can be erased without breaking the chain",
        "Names, emails, phone, card and account numbers are swapped for tokens before any text goes to a model",
        "Agents read through Customs for a stated purpose and get only that purpose's fields; every read is logged",
        "Database rows are tenant-scoped; database roles for public access are revoked (row-level security)",
        "People sign in with Google and act as viewer, approver or owner",
    ]
    if pol.agents:
        m.append(f"Least privilege: {len(pol.agents)} registered agents, each limited to its tools and purposes; any other agent is denied")
    if pol.approvals:
        m.append("Two-person approval: " + "; ".join(f"{r.tool}" + (f" over {r.over:,.0f}" if r.over else "") + f" needs {r.approvers}"
                                                 for r in pol.approvals))
    if pol.shadow:
        m.append(f"Watch only (not enforced) for: {', '.join(pol.shadow)}")
    return m


def _rights(engine, tenant: str | None) -> dict:
    got = _requests(engine, tenant) if engine is not None and tenant else Counter()
    return {"how": "Access, erasure, opt-out and correction requests get a legal deadline (GDPR 30 days, CCPA 45), wait for a "
                   "code sent to the address on file (except opt-outs), and are carried out across every store and connected CRM; "
                   "erasure ends with a sweep that must find nothing.",
            "received": dict(got)}


def _risk(agent_id, scope, purposes, access, pol: Policy, counts, reads, shadow, active) -> dict:
    tools = set(scope.tools) if scope else set(TOOL_RECIPIENT)
    fields = {f for p in purposes for f in access.get(p, [])}
    people = len(counts["people"]) if counts else 0
    # unknown purposes count as personal until someone describes them
    personal = bool(fields) or any(p not in NO_PERSONAL for p in purposes)
    hit = {
        "scoring": bool(fields & SCORING) or "cold_outreach" in purposes,
        "automated_decision": bool(tools & {"issue_refund", "change_account"}) and pol.support.refund_auto_limit > 0,
        "monitoring": False,
        "sensitive": bool(fields & FINANCIAL) or "payables" in purposes,
        "large_scale": people >= LARGE_SCALE_PEOPLE,
        "combining": "cold_outreach" in purposes,
        "vulnerable": False,
        "new_technology": agent_id != "customs-rollback",
        "blocks_rights": False,
    }
    if not personal:
        hit = {k: False for k in hit}
    why = {
        "scoring": "ranks prospects by a fit score to choose who to contact",
        "automated_decision": f"refunds up to {pol.support.refund_auto_limit:,.0f} and account changes go ahead without a person",
        "sensitive": "handles payment card or bank details",
        "large_scale": f"{people:,} people in the record",
        "combining": "combines public web research with the CRM",
        "new_technology": "a language-model agent decides what to do",
    }
    met = [{"id": k, "criterion": label, "why": why.get(k, "")} for k, label in CRITERIA if hit[k]]
    # High: money, card or bank data, or decisions with effect, or three criteria; Medium: any criterion; else Low
    inherent = 2 if (hit["sensitive"] or hit["automated_decision"] or len(met) >= 3) else (1 if met else 0)
    controls, gaps = _controls(agent_id, purposes, tools, fields, pol, active)
    watched = agent_id in shadow or "*" in shadow
    # enforced controls take one level off; watching only, or no agent registry, takes nothing off
    residual = max(0, inherent - 1) if (not watched and pol.agents and len(controls) >= 3) else inherent
    if watched:
        gaps.insert(0, {"gap": "Watched only: Customs records what it would stop but lets the action through",
                        "fix": f"remove {agent_id} from shadow:"})
    r = reads or Counter()
    return {
        "agent": agent_id, "purposes": purposes, "personal_data": personal,
        "dpia_criteria": met, "dpia_likely_required": len(met) >= 2,
        "inherent": LEVELS[inherent] if personal else "None", "residual": LEVELS[residual] if personal else "None",
        "enforced": not watched, "controls": controls, "gaps": gaps,
        "evidence": {"actions_ruled": counts["actions"] if counts else 0, "stopped": counts["stopped"] if counts else 0,
                     "people": people, "reads_given": r.get("allow", 0), "reads_limited": r.get("partial", 0) + r.get("deny", 0)},
    }


def _controls(agent_id, purposes, tools, fields, pol: Policy, active) -> tuple[list[str], list[dict]]:
    c, g = [], []
    if pol.agents:
        c.append(f"Limited to {', '.join(sorted(tools))}")
    if fields:
        c.append(f"Reads only {', '.join(sorted(fields))}")
    if any(p["service"].startswith("Model") for p in active):
        c.append("Personal data masked before any model sees it")
    if "cold_outreach" in purposes:
        c.append("Opt-outs and erasures honoured on every send; suppression lists")
        if pol.consent_required_countries:
            c.append(f"Consent required for {', '.join(pol.consent_required_countries)}")
        else:
            g.append({"gap": "Cold outreach to any country without recorded consent",
                      "fix": "consent_required_countries: [DE, FR, GB]"})
        c.append(f"At most {pol.daily_send_cap_per_agent} sends a day")
        if pol.max_cold_touches:
            c.append(f"Sequence ends after {pol.max_cold_touches} unanswered emails")
        else:
            g.append({"gap": "No limit on cold emails to one person", "fix": "max_cold_touches: 5"})
        c.append("Every claim about a person checked against a dated source")
    if "support" in purposes:
        s = pol.support
        c.append(f"Refunds over {s.refund_auto_limit:,.0f}, or more than {s.refunds_per_customer_30d} in 30 days, wait for a person")
        if s.verify_account_changes:
            c.append("Email and payment changes need a code sent to the address on file")
        else:
            g.append({"gap": "Account changes go through without proof it's the customer", "fix": "support: {verify_account_changes: true}"})
    if "payables" in purposes:
        p = pol.payables
        c.append(f"Three-way match, price within {p.price_tolerance_pct:g}%")
        if p.callback_required:
            c.append(f"Bank changes need a callback to the number on file, then {p.bank_change_cooloff_days} days' cooling-off")
        else:
            g.append({"gap": "Vendor bank changes without a callback", "fix": "payables: {callback_required: true}"})
    if "marketing_content" in purposes:
        c.append("People appear only under a release for that channel; withdrawn or erased never")
    if "operations" in purposes:
        c.append(f"Writes checked against a contract; tables without one: {pol.uncontracted_writes}")
    if any(r.tool in tools for r in pol.approvals):
        c.append("Two-person approval on " + ", ".join(sorted({r.tool for r in pol.approvals if r.tool in tools})))
    for purpose in purposes:
        if purpose not in PURPOSES and purpose not in (pol.processing or {}):
            g.append({"gap": f"Purpose \"{purpose}\" isn't described: no lawful basis or data subjects on record",
                      "fix": f"processing: {{{purpose}: {{name: ..., subjects: [...], basis: ...}}}}"})
        if purpose not in (pol.data_access or DEFAULT_ACCESS):
            c.append(f"Reads nothing for {purpose} (no fields listed)")
    return c, g


def _workspace_gaps(pol: Policy, active) -> list[dict]:
    g = []
    if not (pol.controller or {}).get("contact"):
        g.append({"gap": "No controller contact on the record (Art. 30(1)(a))",
                  "fix": "controller: {name: ..., contact: privacy@..., dpo: ...}"})
    if not pol.retention_days:
        g.append({"gap": "No retention period: message text about people is kept until someone asks for erasure (Art. 5(1)(e))",
                  "fix": "retention_days: 365"})
    if not pol.agents:
        g.append({"gap": "No agent registry: any agent may use any tool", "fix": "agents: {...}"})
    if any(p["location"] == "United States" for p in active):
        g.append({"gap": "Transfers to the United States: record the safeguard for each provider (Data Privacy Framework "
                         "certification or standard contractual clauses)",
                  "fix": "processing notes, or each provider's DPA"})
    return g


def diff(old: dict, new: dict) -> list[str]:
    """What changed in the record between two versions of the rules, in words."""
    out = []
    a = {x["id"]: x for x in old["activities"]}
    b = {x["id"]: x for x in new["activities"]}
    for k in sorted(b.keys() - a.keys()):
        out.append(f"New activity: {b[k]['agent']} for {b[k]['purpose'].replace('_', ' ')}")
    for k in sorted(a.keys() - b.keys()):
        out.append(f"Removed activity: {a[k]['agent']} for {a[k]['purpose'].replace('_', ' ')}")
    for k in sorted(a.keys() & b.keys()):
        for f, label in (("categories", "data read"), ("lawful_basis", "lawful basis"), ("recipients", "recipients"),
                         ("retention", "retention"), ("enforced", "enforced")):
            if a[k][f] != b[k][f]:
                out.append(f"{b[k]['agent']} / {b[k]['purpose'].replace('_', ' ')}: {label} changed")
    ra = {x["agent"]: x for x in old["risk"]}
    for x in new["risk"]:
        o = ra.get(x["agent"])
        if o and (o["residual"], o["dpia_likely_required"]) != (x["residual"], x["dpia_likely_required"]):
            out.append(f"{x['agent']}: residual risk {o['residual']} → {x['residual']}")
    if old["retention"] != new["retention"]:
        out.append("Retention changed")
    return out


def for_workspace(spaces, w, version: int | None = None) -> dict:
    """The record for a workspace's current rules (or a past version), with what changed since the version before."""
    from customs import rule_history as rh
    latest = rh.latest(spaces.engine, w.id) or 1
    v = version or latest
    text = rh.get(spaces.engine, w.id, v) if rh.latest(spaces.engine, w.id) else None
    if text is None:
        if v != latest:
            raise KeyError(v)
        text = spaces.policy_yaml(w.id)
    pol = Policy.model_validate(yaml.safe_load(text) or {})
    current = v == latest
    rec = build(pol, workspace=w.id, name=w.name, version=v, gate=w.gate if current else None,
                engine=spaces.engine if current else None, tenant=w.id, rules_text=text,
                owner=w.is_owner)
    prev = rh.get(spaces.engine, w.id, v - 1) if v > 1 else None
    if prev:
        old = build(Policy.model_validate(yaml.safe_load(prev) or {}), workspace=w.id, name=w.name, version=v - 1, rules_text=prev,
                    owner=w.is_owner)
        rec["changes_since_previous"] = {"from_version": v - 1, "changes": diff(old, rec)}
    else:
        rec["changes_since_previous"] = None
    rec["counts_from_record"] = current
    return rec


def markdown(r: dict) -> str:
    c = r["controller"]
    L = [f"# {r['title']}", "",
         f"Controller: {c['name']} · Contact: {c['contact']} · DPO: {c['dpo']}",
         f"Rules version {r['rules_version']} (fingerprint `{r['rules_fingerprint']}`), generated {r['generated_at']}", "",
         f"> {r['note']}", ""]
    if r.get("changes_since_previous") and r["changes_since_previous"]["changes"]:
        L += [f"## Changed since version {r['changes_since_previous']['from_version']}", ""]
        L += [f"- {x}" for x in r["changes_since_previous"]["changes"]] + [""]
    L += ["## Processing activities", ""]
    for a in r["activities"]:
        L += [f"### {a['name']}", "",
              f"- Agent: `{a['agent']}` · purpose `{a['purpose']}`{'' if a['enforced'] else ' · WATCHED ONLY, not enforced'}",
              f"- Data subjects: {'; '.join(a['subjects']) or 'none'}",
              f"- Personal data: {', '.join(a['categories']) or 'none'}",
              f"- Lawful basis: {a['lawful_basis']}",
              f"- Sources: {'; '.join(a['sources']) or 'not stated'}",
              f"- Recipients: {'; '.join(a['recipients']) or 'none'}",
              f"- Processors: {', '.join(a['processors']) or 'none'}",
              f"- Transfers outside the EU/EEA: {', '.join(a['transfers']) or 'none'}",
              f"- Time limit: {a['retention']}", ""]
    L += ["## Processors", "", "| Processor | Service | Receives | Location |", "| --- | --- | --- | --- |"]
    L += [f"| {p['name']} | {p['service']} | {p['receives']} | {p['location']} |" for p in r["processors"]] + [""]
    L += ["## Where data is kept", ""] + [f"- {s}" for s in r["stores"]] + [""]
    L += ["## Security measures (Art. 32)", ""] + [f"- {m}" for m in r["security_measures"]] + [""]
    L += ["## Rights of data subjects", "", r["rights"]["how"], ""]
    L += ["## Risk assessment by agent", "",
          "Criteria from WP248 rev.01 (EDPB): two or more usually means a DPIA is required.", ""]
    for x in r["risk"]:
        L += [f"### `{x['agent']}`: inherent {x['inherent']}, residual {x['residual']}"
              + (" · DPIA likely required" if x["dpia_likely_required"] else ""), ""]
        if x["dpia_criteria"]:
            L += ["Criteria met:"] + [f"- {m['criterion']}: {m['why']}" for m in x["dpia_criteria"]] + [""]
        if x["controls"]:
            L += ["Controls in the rules:"] + [f"- {m}" for m in x["controls"]] + [""]
        if x["gaps"]:
            L += ["Gaps:"] + [f"- {gp['gap']} (fix: `{gp['fix']}`)" for gp in x["gaps"]] + [""]
        e = x["evidence"]
        L += [f"From the record: {e['actions_ruled']} actions ruled, {e['stopped']} stopped, {e['people']} people, "
              f"{e['reads_given']} reads given, {e['reads_limited']} limited.", ""]
    if r["gaps"]:
        L += ["## Workspace gaps", ""] + [f"- {gp['gap']} (fix: `{gp['fix']}`)" for gp in r["gaps"]] + [""]
    return "\n".join(L)
