"""Real incoming mail through Resend Inbound (free, no domain needed: the <id>.resend.app receiving address).

Setup: in Resend, Emails → Receiving → copy the receiving domain into RESEND_INBOUND_DOMAIN; Webhooks → add
<base>/v1/inbound/resend for the email.received event and copy its signing secret into RESEND_WEBHOOK_SECRET.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
import time

import httpx

TOLERANCE_S = 300
_RUN = re.compile(r"reply\+([a-f0-9]{6,40})@", re.I)


def verify(raw: bytes, headers, secret: str | None = None, now: float | None = None) -> bool:
    """Resend signs webhooks the Svix way: HMAC-SHA256 over "<id>.<timestamp>.<body>" with the decoded secret."""
    secret = secret or os.getenv("RESEND_WEBHOOK_SECRET") or ""
    if not secret:
        return False
    sid, ts, sigs = headers.get("svix-id"), headers.get("svix-timestamp"), headers.get("svix-signature") or ""
    if not (sid and ts):
        return False
    try:
        if abs((now or time.time()) - int(ts)) > TOLERANCE_S:
            return False
        key = base64.b64decode(secret.split("_", 1)[1] if secret.startswith("whsec_") else secret)
    except (ValueError, TypeError):
        return False
    expected = base64.b64encode(hmac.new(key, f"{sid}.{ts}.".encode() + raw, hashlib.sha256).digest()).decode()
    return any(hmac.compare_digest(expected, part.split(",", 1)[-1]) for part in sigs.split())


def run_id_from(to: list[str] | str) -> str | None:
    for addr in [to] if isinstance(to, str) else to:
        m = _RUN.search(addr or "")
        if m:
            return m.group(1).lower()
    return None


def fetch_text(email_id: str | None, client: httpx.Client | None = None) -> str | None:
    """The webhook carries only metadata; the body comes from Resend's received-emails API."""
    key = os.getenv("RESEND_API_KEY")
    if not (email_id and key):
        return None
    try:
        from customs.http import using
        with using(client, timeout=15) as h:
            r = h.get(f"https://api.resend.com/emails/receiving/{email_id}", headers={"Authorization": f"Bearer {key}"})
        r.raise_for_status()
        d = r.json()
    except (httpx.HTTPError, ValueError):
        return None
    text = d.get("text")
    if not text and d.get("html"):
        text = re.sub(r"<[^>]+>", " ", re.sub(r"<br\s*/?>|</p>", "\n", d["html"], flags=re.I))
    return text


def strip_quoted(text: str) -> str:
    """Keep what they wrote, not the quoted email underneath it."""
    out = []
    for line in (text or "").splitlines():
        if line.startswith(">") or re.match(r"^\s*On .+wrote:\s*$", line) or line.strip() in ("--", "-----Original Message-----"):
            break
        out.append(line)
    return "\n".join(out).strip()
