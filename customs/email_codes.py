"""One-time codes by email, through Resend (free, already used for the inbox copies): the account-change code
really goes out, and the change goes ahead only with the right code back.

The demo's customers are fictional, so the code goes to the owner's inbox (CUSTOMS_DELIVER_TO), standing in for
the address on file. Only a keyed hash of the code is stored, it expires in 10 minutes, and five wrong tries
burn it.

Vendor bank changes deliberately don't use this: an email code goes to the same inbox an attacker may control,
which is the whole trick of bank-change fraud. That check stays a call to the phone number on file.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
from datetime import timedelta

from customs import clock

TTL = timedelta(minutes=10)
MAX_TRIES = 5


def _key() -> bytes:
    return (os.getenv("CUSTOMS_PII_KEY") or os.getenv("RESEND_API_KEY") or "customs-dev").encode()


def _hash(scope: str, code: str) -> str:
    return hmac.new(_key(), f"{scope}:{code.strip()}".encode(), hashlib.sha256).hexdigest()


def send(accounts, mailer, scope: str, what: str) -> dict:
    code = f"{secrets.randbelow(10**6):06d}"
    accounts.record("code", order_id=scope, extra={"hash": _hash(scope, code), "expires": (clock.now() + TTL).isoformat(),
                                                    "tries": 0})
    r = mailer.send(f"Your Juniper Goods code: {code}",
                    f"Your code to confirm {what} is {code}. It expires in 10 minutes.\n\n"
                    "If you didn't ask for this, ignore this email and nothing will change.\n\n"
                    "--\nSent by Customs (demo): this inbox stands in for the customer's address on file.")
    return {"sent": r.get("delivered", False), "channel": "email", "to": ", ".join(mailer.allow)}


def check(accounts, scope: str, code: str) -> bool:
    import json

    from sqlalchemy import select, update

    from customs import db
    p = db.payments
    with accounts.engine.begin() as c:
        row = c.execute(select(p.c.id, p.c.json).where(p.c.tenant == accounts.tenant, p.c.kind == "code",
                                                       p.c.order_id == scope).order_by(p.c.created_at.desc())).first()
        if row is None:
            return False
        d = json.loads(row[1])
        from datetime import datetime
        if d.get("used") or d["tries"] >= MAX_TRIES or clock.now() > datetime.fromisoformat(d["expires"]):
            return False
        ok = hmac.compare_digest(d["hash"], _hash(scope, code or ""))
        d["tries"] += 1
        d["used"] = ok
        c.execute(update(p).where(p.c.id == row[0]).values(json=json.dumps(d)))
    return ok
