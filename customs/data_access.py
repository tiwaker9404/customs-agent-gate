"""Privacy on what agents read, not only on what they do.

An agent asks Customs for a person's data and says why (its purpose). It gets only the fields the rules allow for
that purpose, nothing at all for someone who was erased (or who opted out, for outreach), and every read is
logged under the person's one-way fingerprint, so their receipt shows who read what about them, and why. The log
never holds the person's address.

`mask` / `unmask` keep personal data away from models: emails, phone numbers, card and account numbers, and any
names the caller names are swapped for tokens before a prompt leaves, and put back in what comes back.
"""

from __future__ import annotations

import json
import re
import uuid

from sqlalchemy import delete, insert, select

from customs import clock, db
from customs.privacy import subject_id

# Which fields each purpose may read. Anything else is withheld; a purpose not listed reads nothing.
DEFAULT_ACCESS = {
    "cold_outreach": ["name", "email", "company", "title", "status", "fit_score", "consented_purposes", "opted_out"],
    "support": ["name", "email", "orders", "card", "status"],
    "marketing_content": ["name", "release"],
    "payables": [],
    "privacy": ["name", "email", "company", "status", "consented_purposes", "opted_out", "orders", "card", "release"],
}


def record_for(gate, email: str) -> dict:
    """Everything the workspace knows about a person, across its stores (what a read is filtered from)."""
    e = email.lower()
    out: dict = {}
    c = gate.crm.get_contact(e)
    if c is not None:
        out.update({"email": c.email, "name": getattr(c, "name", None), "company": getattr(c, "company", None),
                    "status": getattr(c, "status", None), "fit_score": getattr(c, "fit_score", None),
                    "consented_purposes": c.consented_purposes, "opted_out": bool(c.opted_out_at)})
    acc = getattr(gate, "accounts", None)
    cust = acc.customer(e) if acc is not None else None
    if cust:
        out.update({"email": cust["email"], "name": cust.get("name") or out.get("name"), "card": cust.get("card")})
        from customs.support import data as store
        out["orders"] = [o["id"] for o in store()["orders"] if o["customer"] == cust["original_email"]]
    from customs.content import data as content
    rel = next((r for r in content()["releases"] if r.get("person") == e), None)
    if rel:
        out["name"] = out.get("name") or rel["name"]
        out["release"] = {"channels": rel["channels"], "withdrawn": rel.get("withdrawn_days_ago") is not None}
    return {k: v for k, v in out.items() if v not in (None, "", [])}


def read(gate, tenant: str, *, agent_id: str, purpose: str, email: str, fields: list[str] | None = None, run_id: str | None = None) -> dict:
    e = (email or "").lower()
    sid = subject_id(e)
    pol = gate.policy
    scope = pol.agents.get(agent_id) if pol.agents else None
    allowed = list((pol.data_access or DEFAULT_ACCESS).get(purpose, []))
    reason = None
    if pol.agents and scope is None:
        reason = f"agent {agent_id} is not registered"
    elif scope is not None and purpose not in scope.purposes:
        reason = f"agent {agent_id} may not act for purpose \"{purpose}\""
    elif sid in getattr(gate.crm, "erased", set()):
        reason = "this person was erased; nothing about them is given out"
    full = {} if reason else record_for(gate, e)
    if not reason and purpose == "cold_outreach" and full.get("opted_out"):
        reason = "this person opted out of outreach"
    if not reason and not full:
        reason = "no record of this person"
    if not reason and purpose == "marketing_content" and not (full.get("release") and not full["release"]["withdrawn"]):
        reason = "marketing may only read people with a release to appear in public"
    want = list(fields) if fields else list(full)
    given = {k: full[k] for k in want if k in full and k in allowed} if not reason else {}
    withheld = sorted(set(want) - set(given)) if not reason else sorted(set(want))
    decision = "deny" if reason else ("partial" if withheld else "allow")
    if decision == "partial":
        reason = f"{', '.join(withheld)} {'is' if len(withheld) == 1 else 'are'} not needed for {purpose.replace('_', ' ')}"
    if given and hasattr(gate, "sessions"):
        gate.sessions.note_read(run_id)  # this run has now touched a person's data
    entry = {"id": uuid.uuid4().hex[:12], "agent": agent_id, "purpose": purpose, "fields": sorted(given), "withheld": withheld,
             "decision": decision, "reason": reason, "run_id": run_id, "at": clock.now().isoformat()}
    with gate.audit.engine.begin() as c:
        c.execute(insert(db.data_access).values(tenant=tenant, id=entry["id"], subject=sid, json=json.dumps(entry),
                                                created_at=clock.now()))
    gate.audit.append(f"read:{entry['id']}", "data_read", {"subject": sid, **{k: entry[k] for k in
                                                              ("agent", "purpose", "fields", "withheld", "decision", "at")}})
    return {**entry, "subject": sid, "data": given}


def reads_for(engine, tenant: str, email: str) -> list[dict]:
    t = db.data_access
    with engine.connect() as c:
        rows = c.execute(select(t.c.json).where(t.c.tenant == tenant, t.c.subject == subject_id(email))
                         .order_by(t.c.created_at)).all()
    return [json.loads(r[0]) for r in rows]


def forget(engine, tenant: str, email: str) -> int:
    """Erasure: the read log keeps no address, but its rows are tied to the person's fingerprint; drop them too."""
    t = db.data_access
    with engine.begin() as c:
        return c.execute(delete(t).where(t.c.tenant == tenant, t.c.subject == subject_id(email))).rowcount or 0


# --- keep personal data away from models ------------------------------------------------------
_PATTERNS = [
    ("EMAIL", re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")),
    ("SSN", re.compile(r"\b\d{3}-\d{2}-\d{4}\b")),
    ("IBAN", re.compile(r"\b[A-Z]{2}\d{2}[A-Z0-9]{11,30}\b")),
    ("PHONE", re.compile(r"\+\d[\d ().-]{7,}\d")),  # international numbers, which always start with +
    ("NUMBER", re.compile(r"\b(?:\d[ -]?){12,19}\b")),  # card and account numbers before phone
    ("PHONE", re.compile(r"(?:\+\d{1,3}[\s.-]?)?(?:\(\d{3}\)|\d{3})[\s.-]\d{3}[\s.-]\d{4}\b")),
]


# Tier 2: personal data with no fixed shape, found by its context. Names nobody listed (after a greeting, a sign-off,
# a title, "my name is"), street addresses and dates of birth. Patterns, not a model: fast (well under a millisecond),
# predictable, and the same on every server. A team that self-hosts can add a local NER model (Presidio or GLiNER):
# if `presidio_analyzer` is installed, its PERSON and LOCATION hits are masked too.
_NAME = r"[A-Z][a-z]+(?:[-'][A-Z][a-z]+)?(?:\s+[A-Z][a-z]+(?:[-'][A-Z][a-z]+)?)?"
_NOT_NAMES = {"Team", "There", "All", "Everyone", "Folks", "Thanks", "Regards", "Best", "Hello", "Hi", "Dear", "Support",
              "Sales", "Customer", "Sir", "Madam", "Friend", "Again", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday"}
_CONTEXT = [
    ("PERSON", re.compile(rf"\b(?:Mr|Mrs|Ms|Mx|Dr|Prof)\.?\s+({_NAME})")),
    ("PERSON", re.compile(rf"(?m)^(?i:hi|hello|hey|dear)\s+({_NAME})\s*[,!]")),
    ("PERSON", re.compile(rf"\b(?i:my name is|this is|i am|i'm)\s+({_NAME})\b")),
    ("PERSON", re.compile(rf"(?m)^(?i:thanks|thank you|best|regards|cheers|sincerely)[,!]?[ \t]*\n[ \t]*({_NAME})[ \t]*$")),
    ("ADDRESS", re.compile(r"\b(\d{1,5}\s+(?:[A-Z][a-z]+\s){1,3}(?:Street|St|Avenue|Ave|Road|Rd|Boulevard|Blvd|Lane|Ln|Drive|Dr|"
                           r"Court|Ct|Way|Place|Pl|Terrace|Close|Strasse|Straße)\.?(?:,?\s+(?:Apt|Suite|Unit|#)\s*\w+)?)")),
    ("DOB", re.compile(r"(?i)\b(?:born(?: on)?|date of birth|d\.?o\.?b\.?|birthday)[:\s]+"
                       r"(\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}|\d{4}-\d{2}-\d{2}|[A-Z][a-z]+ \d{1,2},? \d{4}|\d{1,2} [A-Z][a-z]+ \d{4})")),
]


def _presidio(text: str) -> list[tuple[str, str]]:
    try:
        from presidio_analyzer import AnalyzerEngine  # optional, self-hosted tiers
    except Exception:
        return []
    global _ANALYZER
    try:
        _ANALYZER = globals().get("_ANALYZER") or AnalyzerEngine()
        hits = _ANALYZER.analyze(text=text, entities=["PERSON", "LOCATION"], language="en")
    except Exception:
        return []
    return [("PERSON" if h.entity_type == "PERSON" else "ADDRESS", text[h.start:h.end]) for h in hits if h.score >= .6]


def mask(text: str, names: list[str] | None = None, tokens: dict[str, str] | None = None) -> tuple[str, dict[str, str]]:
    """Swap personal data for tokens. Returns the masked text and token -> original (to unmask the answer)."""
    tokens = {} if tokens is None else tokens
    back = {v: k for k, v in tokens.items()}

    def tok(kind: str, value: str) -> str:
        if value in back:
            return back[value]
        t = f"<{kind}_{sum(1 for k in tokens if k.startswith('<' + kind)) + 1}>"
        tokens[t], back[value] = value, t
        return t

    # addresses first, so a name inside one (dana@...) goes out as the whole address, then names in any case
    text = _PATTERNS[0][1].sub(lambda m: tok("EMAIL", m.group()), text)
    for n in sorted({n for n in (names or []) if n and len(n) > 1}, key=len, reverse=True):
        text = re.sub(rf"\b{re.escape(n)}\b", lambda m: tok("PERSON", m.group()), text, flags=re.IGNORECASE)
    for kind, pat in _PATTERNS[1:]:
        text = pat.sub(lambda m: tok(kind, m.group()), text)
    # tier 2: names, addresses and birth dates found by context; a name found once is masked everywhere it appears
    found = []
    for kind, pat in _CONTEXT:
        for m in pat.finditer(text):
            v = m.group(1).strip()
            if kind == "PERSON" and (v.split()[0] in _NOT_NAMES or v.startswith("<")):
                continue
            found.append((kind, v))
    found += _presidio(text)
    for kind, v in sorted(set(found), key=lambda kv: -len(kv[1])):
        if v and not v.startswith("<"):
            text = re.sub(rf"(?<![\w<]){re.escape(v)}(?!\w)", lambda m, k=kind: tok(k, m.group()), text)
    return text, tokens


def unmask(text: str | None, tokens: dict[str, str]) -> str | None:
    if text is None:
        return None
    for t, v in tokens.items():
        text = text.replace(t, v)
    return text
