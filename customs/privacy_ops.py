"""Privacy operations: the requests people make about their own data, handled the same way for every agent.

A request (access, erasure, opt-out, correction) arrives from a form, the API, or an email the inbound reader
recognises. It gets a legal deadline (GDPR: 30 days; CCPA: 45), waits for the person to prove it's them (a code
sent to the address on file) unless it only restricts use, and is then carried out everywhere Customs keeps data.
Erasure ends with a sweep of every store for the address; the request is closed only if nothing is left.
"""

from __future__ import annotations

import json
import re
import uuid
from datetime import timedelta

from sqlalchemy import delete, insert, select, update

from customs import clock, db

KINDS = ("access", "erasure", "opt_out", "correction")
DEADLINE_DAYS = {"GDPR": 30, "CCPA": 45}

_ERASE = re.compile(r"\b(delete|erase|remove) (?:all )?(?:of )?(?:my|our) (?:personal )?(?:data|information|details|records)\b|"
                    r"\bright to (?:be forgotten|erasure)\b|\bforget me\b", re.I)
_ACCESS = re.compile(r"\b(what|which) (?:personal )?(?:data|information) (?:do you|you) (?:have|hold|store|keep)|"
                     r"\b(?:subject access|access) request\b|\bcopy of (?:my|all my) (?:personal )?data\b|\bDSAR\b", re.I)
_NOSELL = re.compile(r"\bdo not sell\b|\bdon'?t sell my\b|\bopt out of (?:the )?sale\b", re.I)


def detect(text: str) -> str | None:
    """A privacy request in an email, if there is one."""
    t = text or ""
    if _ERASE.search(t):
        return "erasure"
    if _ACCESS.search(t):
        return "access"
    if _NOSELL.search(t):
        return "opt_out"
    return None


def law_for(text: str = "", country: str | None = None) -> str:
    if re.search(r"\bCCPA\b|\bCalifornia\b|\bdo not sell\b", text or "", re.I) or (country or "").upper() == "US":
        return "CCPA"
    return "GDPR"


class Requests:
    def __init__(self, engine, tenant: str) -> None:
        self.engine, self.tenant = engine, tenant

    def open(self, email: str, kind: str, source: str, text: str = "", country: str | None = None) -> dict:
        if kind not in KINDS:
            raise ValueError(f"unknown request kind: {kind}")
        law = law_for(text, country)
        now = clock.now()
        rid = "pr_" + uuid.uuid4().hex[:10]
        # restricting use (opt-out) needs no proof: honouring it can only protect the person. Seeing or deleting
        # data does, or anyone could ask for someone else's records.
        status = "verified" if kind == "opt_out" else "awaiting_verification"
        row = {"id": rid, "email": email.lower(), "kind": kind, "source": source, "law": law,
               "received_at": now.isoformat(), "due_at": (now + timedelta(days=DEADLINE_DAYS[law])).isoformat(),
               "status": status, "text": (text or "")[:2000], "events": [{"at": now.isoformat(), "what": f"received via {source}"}]}
        with self.engine.begin() as c:
            c.execute(insert(db.privacy_requests).values(tenant=self.tenant, id=rid, email=row["email"], kind=kind,
                                                         status=status, created_at=now, json=json.dumps(row)))
        return row

    def get(self, rid: str) -> dict | None:
        t = db.privacy_requests
        with self.engine.connect() as c:
            r = c.execute(select(t.c.json).where(t.c.tenant == self.tenant, t.c.id == rid)).first()
        return json.loads(r[0]) if r else None

    def list(self) -> list[dict]:
        t = db.privacy_requests
        with self.engine.connect() as c:
            rows = c.execute(select(t.c.json).where(t.c.tenant == self.tenant).order_by(t.c.created_at.desc())).all()
        out = []
        now = clock.now()
        for (j,) in rows:
            r = json.loads(j)
            from datetime import datetime
            r["days_left"] = (datetime.fromisoformat(r["due_at"]) - now).days
            out.append(r)
        return out

    def save(self, r: dict, event: str | None = None) -> dict:
        if event:
            r.setdefault("events", []).append({"at": clock.now().isoformat(), "what": event})
        t = db.privacy_requests
        with self.engine.begin() as c:
            c.execute(update(t).where(t.c.tenant == self.tenant, t.c.id == r["id"]).values(
                status=r["status"], json=json.dumps(r, default=str)))
        return r

    def forget_email(self, email: str) -> None:
        """After an erasure, the request keeps only what proves it was done, not the address."""
        t = db.privacy_requests
        with self.engine.begin() as c:
            rows = c.execute(select(t.c.id, t.c.json).where(t.c.tenant == self.tenant, t.c.email == email.lower())).all()
            for rid, j in rows:
                r = json.loads(j)
                r["email"], r["text"] = "[erased]", ""
                c.execute(update(t).where(t.c.tenant == self.tenant, t.c.id == rid).values(email="[erased]", json=json.dumps(r)))


def export(w, email: str) -> dict:
    from customs.data_access import reads_for
    """Everything this workspace holds about one person, from every store, in one bundle (an access request)."""
    e = email.lower()
    contact = w.gate.crm.get_contact(e)
    with w.gate.audit.engine.connect() as c:
        runs = [json.loads(j) for (j,) in c.execute(select(db.runs.c.json).where(db.runs.c.tenant == w.id)).all()]
        pays = c.execute(select(db.payments.c.kind, db.payments.c.order_id, db.payments.c.amount, db.payments.c.destination,
                                db.payments.c.created_at).where(db.payments.c.tenant == w.id, db.payments.c.customer == e)).all()
    mine = [r for r in runs if ((r.get("recipient") or {}).get("email") or "").lower() == e
            or ((r.get("trace") or [{}])[0].get("from") or "").lower() == e]
    acc = w.gate.accounts.customer(e) if getattr(w.gate, "accounts", None) else None
    return {
        "person": e, "generated_at": clock.now().isoformat(),
        "crm_record": contact.model_dump(mode="json") if contact else None,
        "store_account": {k: acc[k] for k in ("email", "name", "card")} if acc else None,
        "emails_and_replies": [{"when": r.get("filed_at"), "kind": r.get("kind") or "outbound", "subject": r.get("subject"),
                                "body": r.get("body"), "their_message": r.get("reply"), "ruling": r.get("decision")}
                               for r in mine],
        "payments": [{"kind": k, "order": o, "amount": a, "to": d, "when": t.isoformat() if t else None}
                     for k, o, a, d, t in pays],
        "uses": w.gate.receipt(e)["uses"],
        "reads": reads_for(w.gate.audit.engine, w.id, e),
    }


def erase_everywhere(w, store, email: str, connectors=None) -> dict:
    """Erasure across every store Customs keeps, plus the connected CRMs, then a sweep proving nothing is left."""
    e = email.lower()
    # Capture known full name before CRM/account deletion so runs & sweep can verify it is gone too.
    known_name = None
    contact = w.gate.crm.get_contact(e)
    if contact and getattr(contact, "name", None):
        known_name = contact.name
    acc = getattr(w.gate, "accounts", None)
    cust = acc.customer(e) if acc is not None else None
    if not known_name and cust and cust.get("name"):
        known_name = cust["name"]
    full_name = known_name.strip() if (known_name and " " in known_name.strip() and len(known_name.strip()) >= 4) else None

    base = w.gate.erase(e, store)  # vault, CRM, review queue, outbox, evidence, plus the suppression fingerprint
    redacted_runs = 0
    with w.gate.audit.engine.begin() as c:
        for rid, j in c.execute(select(db.runs.c.run_id, db.runs.c.json).where(db.runs.c.tenant == w.id)).all():
            jl = j.lower()
            if e in jl or (full_name and full_name.lower() in jl):
                r = _scrub(json.loads(j), e, name=full_name)
                c.execute(update(db.runs).where(db.runs.c.tenant == w.id, db.runs.c.run_id == rid).values(json=json.dumps(r)))
                redacted_runs += 1
        pay = c.execute(update(db.payments).where(db.payments.c.tenant == w.id, db.payments.c.customer == e)
                        .values(customer="[erased]", destination="[erased]")).rowcount
        ev = c.execute(delete(db.evidence).where(db.evidence.c.tenant == w.id, db.evidence.c.json.ilike(f"%{e}%"))).rowcount
        from customs.privacy import subject_id  # the read log is keyed to their fingerprint, never their address
        c.execute(delete(db.data_access).where(db.data_access.c.tenant == w.id, db.data_access.c.subject == subject_id(e)))
        # before/after images kept for rollback: a person's erasure outranks being able to undo a write about them
        c.execute(delete(db.undo).where(db.undo.c.tenant == w.id, (db.undo.c.target.ilike(f"%{e}%"))
                                        | db.undo.c.before.ilike(f"%{e}%") | db.undo.c.after.ilike(f"%{e}%")))
        for t in (db.eval_cases, db.holds):  # reviewed and waiting actions that named them
            col = t.c.json if "json" in t.c else t.c.action
            c.execute(delete(t).where(t.c.tenant == w.id, col.ilike(f"%{e}%")))
    external = []
    for name, conn in (connectors or {}).items():
        if conn is not None and getattr(conn, "enabled", False) and hasattr(conn, "delete_contact"):
            try:
                external.append({"system": name, **conn.delete_contact(e)})
            except Exception as exc:  # noqa: BLE001
                external.append({"system": name, "deleted": False, "error": type(exc).__name__})
    Requests(w.gate.audit.engine, w.id).forget_email(e)
    left = sweep(w, e)
    result = {**base, "runs_redacted": redacted_runs, "payments_redacted": pay,
              "evidence_rows_deleted": ev + base.get("evidence_deleted", 0),
              "connected_systems": external, "remaining": left, "verified_gone": not left}
    if result["verified_gone"]:
        from customs import signing
        latest = w.gate.audit.entries(limit=1)
        head = latest[0]["hash"] if latest else None
        result["certificate"] = signing.erasure_certificate(result, workspace=w.id, chain_head=head)
    return result


def sweep(w, email: str) -> list[str]:
    """Every store that still contains the address (or read-log fingerprint). Empty means erasure is complete."""
    from customs.privacy import subject_id
    e = email.lower()
    sid = subject_id(e)
    found = []
    with w.gate.audit.engine.connect() as c:
        for t in (db.runs, db.outbox, db.evidence, db.contacts, db.holds, db.eval_cases, db.payments, db.privacy_requests,
                  db.vault, db.audit, db.rulings, db.undo, db.records):
            cols = [col for col in t.c if isinstance(col.type, db.Text) or isinstance(col.type, db.String)]
            cols = [col for col in cols if col.name not in ("tenant",)]
            for col in cols:
                n = c.execute(select(col).where(t.c.tenant == w.id, col.ilike(f"%{e}%")).limit(1)).first()
                if n:
                    found.append(f"{t.name}.{col.name}")
                    break
        if c.execute(select(db.data_access.c.id).where(db.data_access.c.tenant == w.id,
                                                      db.data_access.c.subject == sid).limit(1)).first():
            found.append("data_access.subject")
    return found


def _scrub(obj, email: str, name: str | None = None):
    """Replace the person's address, full name, and the text written to or by them, with a marker."""
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if k in ("body", "reply", "text", "subject") and isinstance(v, str):
                out[k] = "[erased]"
            else:
                out[k] = _scrub(v, email, name=name)
        return out
    if isinstance(obj, list):
        return [_scrub(x, email, name=name) for x in obj]
    if isinstance(obj, str):
        s = obj
        if email and email in s.lower():
            s = re.sub(re.escape(email), "[erased]", s, flags=re.I)
        if name and name.lower() in s.lower():
            s = re.sub(re.escape(name), "[erased]", s, flags=re.I)
        return s
    return obj


def retention_sweep(w, days: int) -> dict:
    """Clear message text from runs older than the retention period. The rulings, the record chain and the counts
    stay, so the history still proves what happened; only the words people wrote or received are gone."""
    from datetime import datetime
    cutoff = clock.now() - timedelta(days=days)
    cleared = 0
    with w.gate.audit.engine.begin() as c:
        for rid, j in c.execute(select(db.runs.c.run_id, db.runs.c.json).where(db.runs.c.tenant == w.id)).all():
            r = json.loads(j)
            when = r.get("filed_at")
            if not when or r.get("retention_cleared") or datetime.fromisoformat(when) >= cutoff:
                continue
            email = ((r.get("recipient") or {}).get("email") or "").lower()
            r = _scrub(r, email) if email else r
            for k in ("body", "reply", "subject"):
                if isinstance(r.get(k), str):
                    r[k] = "[cleared after retention period]"
            r["retention_cleared"] = clock.now().isoformat()
            c.execute(update(db.runs).where(db.runs.c.tenant == w.id, db.runs.c.run_id == rid).values(json=json.dumps(r)))
            cleared += 1
    return {"retention_days": days, "cutoff": cutoff.isoformat(), "runs_cleared": cleared}
