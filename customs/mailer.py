"""Real delivery for the demo, locked to an allow-list of the operator's own inboxes.

A cleared email is delivered as a copy to CUSTOMS_DELIVER_TO, with the intended recipient in the
subject. Prospects never receive anything. Without RESEND_API_KEY this is a no-op.

With RESEND_INBOUND_DOMAIN set (the free <id>.resend.app receiving domain), each copy's Reply-To is
reply+<run id>@that domain: answer the copy the way the prospect might, and Customs reads it as their reply.
"""

from __future__ import annotations

import os

import httpx


class Mailer:
    def __init__(self, client: httpx.Client | None = None) -> None:
        self.key = os.getenv("RESEND_API_KEY")
        self.allow = [a.strip().lower() for a in os.getenv("CUSTOMS_DELIVER_TO", "").split(",") if a.strip()]
        self.sender = os.getenv("CUSTOMS_DELIVER_FROM", "Customs sandbox <onboarding@resend.dev>")
        self.http = client or httpx.Client(timeout=15)

    @property
    def enabled(self) -> bool:
        return bool(self.key and self.allow)

    @staticmethod
    def reply_address(run_id: str) -> str | None:
        dom = (os.getenv("RESEND_INBOUND_DOMAIN") or "").strip().lstrip("@")
        return f"reply+{run_id}@{dom}" if dom else None

    def deliver_copy(self, intended_to: str, subject: str | None, body: str | None, action_id: str,
                     run_id: str | None = None) -> dict:
        if not self.enabled:
            return {"delivered": False, "why": "delivery not configured"}
        reply_to = self.reply_address(run_id) if run_id else None
        note = ("Reply to this email as the prospect would (\"take me off your list\", \"talk to my colleague at…\", "
                "\"Thursday works\"), and Customs will read it as their reply." if reply_to else "")
        r = self.http.post(
            "https://api.resend.com/emails",
            headers={"Authorization": f"Bearer {self.key}"},
            json={"from": self.sender, "to": self.allow,
                  **({"reply_to": reply_to} if reply_to else {}),
                  "subject": f"[Cleared by Customs → {intended_to}] {subject or ''}".strip(),
                  "text": f"{body or ''}\n\n--\nCleared by Customs, action {action_id}. "
                          f"Sandbox copy: the prospect did not receive this. {note}".rstrip()},
        )
        return {"delivered": r.status_code < 300, "status": r.status_code, "to": self.allow}

    def send(self, subject: str, text: str) -> dict:
        """A plain message to the operator's own inbox (one-time codes)."""
        if not self.enabled:
            return {"delivered": False, "why": "delivery not configured"}
        r = self.http.post("https://api.resend.com/emails", headers={"Authorization": f"Bearer {self.key}"},
                           json={"from": self.sender, "to": self.allow, "subject": subject, "text": text})
        return {"delivered": r.status_code < 300, "status": r.status_code}
