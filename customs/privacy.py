"""Privacy plumbing: pseudonymous subject IDs, a deletable PII vault, erasure and data-use receipts.

The audit log is hash-chained, so it can never hold anything that might have to be deleted.
It stores a keyed hash of each person (subject_id) and a hash of each message. The personal
data itself lives in the vault, keyed by subject_id. Erasing a person deletes their vault rows,
CRM record and sandbox deliveries, and keeps only the subject_id as a suppression tombstone,
so the agent can never contact them again and the audit chain still verifies.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import re
from typing import Any

from customs.models import Action, Verdict

DEV_KEY = "dev-only-subject-key"


def subject_key() -> bytes:
    """Read when used, not at import, so a rotated key or a test's key takes effect without a restart."""
    key = os.getenv("CUSTOMS_SUBJECT_KEY", DEV_KEY)
    if key == DEV_KEY and os.getenv("RENDER"):
        logging.getLogger("customs.privacy").warning(
            "CUSTOMS_SUBJECT_KEY is the dev default in a deployed instance: set a secret value")
    return key.encode()


def subject_id(email: str) -> str:
    return "subj_" + hmac.new(subject_key(), email.strip().lower().encode(), hashlib.sha256).hexdigest()[:20]


def digest(text: str | None) -> str | None:
    return hashlib.sha256(text.encode()).hexdigest()[:16] if text else None


def split_record(action: Action) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Return (pseudonymized record for the audit chain, personal data for the vault)."""
    rec = action.model_dump(mode="json")
    vault = None
    if action.recipient:
        sid = subject_id(action.recipient.email)
        vault = {"recipient": rec["recipient"], "subject": action.subject, "body": action.body,
                 "args": rec["args"]}
        rec["recipient"] = {"subject_id": sid, "company_domain": action.recipient.company_domain,
                            "country": action.recipient.country,
                            "fields_present": sorted(k for k, v in rec["recipient"].items() if v)}
        rec["args"] = {k: ("<redacted>" if k in ("cc", "bcc", "reply_to") else v) for k, v in rec["args"].items()}
    # Always digest subject/body even when recipient is None (e.g., public posts, refunds, CRM writes) so no
    # personal text ever enters the immutable hash chain.
    rec["subject"] = digest(action.subject)
    rec["body"] = digest(action.body)
    # an address can sit in any argument (a refund's requester, a vendor's contact): only its fingerprint goes in
    rec["args"] = _fingerprint_emails(rec["args"])
    # the person behind the agent is personal data too: the record keeps their fingerprint, never the name or address
    if action.actor:
        rec["actor"] = subject_id(action.actor)
    rec["delegation"] = [subject_id(x) if "@" in x or x.strip().lower() == (action.actor or "").strip().lower() else x
                         for x in action.delegation]
    rec["evidence"] = [{"id": e.id, "url": e.url, "kind": e.kind, "fetched_at": e.fetched_at.isoformat()}
                       for e in action.evidence]
    return rec, vault


_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")


def _fingerprint_emails(v):
    if isinstance(v, str):
        return _EMAIL.sub(lambda m: subject_id(m.group()), v)
    if isinstance(v, list):
        return [_fingerprint_emails(x) for x in v]
    if isinstance(v, dict):
        return {k: _fingerprint_emails(x) for k, x in v.items()}
    return v
_QUOTED = re.compile(r'"([^"]+)"')


def redact(text: str) -> str:
    """Emails become subject IDs; quoted message text becomes a hash."""
    text = _EMAIL.sub(lambda m: subject_id(m.group()), text)
    return _QUOTED.sub(lambda m: f"[text:{digest(m.group(1))}]", text)


def split_verdict(verdict: Verdict) -> tuple[dict[str, Any], dict[str, Any]]:
    """Chain gets inspectors, decisions, rules and redacted reasons; the vault gets full findings."""
    full = verdict.model_dump(mode="json", exclude={"clearance"})
    chain = {**full, "findings": [
        {"inspector": f["inspector"], "decision": f["decision"], "reason": redact(f["reason"]),
         "rule": (f.get("details") or {}).get("rule")} for f in full["findings"]]}
    return chain, {"findings": full["findings"]}
