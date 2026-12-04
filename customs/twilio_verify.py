"""Twilio Verify: real one-time codes, for the two places the demo otherwise takes a person's word for it.

- An account change (support) waits for a code sent to the customer; with Twilio it's really texted, and the
  change goes ahead only if Twilio says the code that came back is right.
- A vendor's new bank details wait for a call to the number on file; with Twilio, Customs places that call and
  reads out a code, and the reviewer types in the code the vendor read back to them.

The demo's customers and vendors are fictional, so the text or call goes to TWILIO_TEST_PHONE, standing in for
the number on file (a Twilio trial can only reach phone numbers you've verified). Owner workspace only. Set
TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN, TWILIO_VERIFY_SERVICE_SID and TWILIO_TEST_PHONE (E.164, e.g. +14155550100).
"""

from __future__ import annotations

import os

import httpx


class Twilio:
    def __init__(self, client: httpx.Client | None = None) -> None:
        self.sid = os.getenv("TWILIO_ACCOUNT_SID") or ""
        self.token = os.getenv("TWILIO_AUTH_TOKEN") or ""
        self.service = os.getenv("TWILIO_VERIFY_SERVICE_SID") or ""
        self.phone = (os.getenv("TWILIO_TEST_PHONE") or "").replace(" ", "")
        self.http = client or httpx.Client(timeout=20)

    @property
    def enabled(self) -> bool:
        return bool(self.sid and self.token and self.service and self.phone.startswith("+"))

    def masked(self) -> str:
        return f"{self.phone[:-4].translate(str.maketrans('0123456789', '•' * 10))}{self.phone[-4:]}" if self.phone else ""

    def _post(self, path: str, data: dict) -> dict:
        r = self.http.post(f"https://verify.twilio.com/v2/Services/{self.service}/{path}", data=data,
                           auth=(self.sid, self.token))
        body = r.json() if r.content else {}
        if r.status_code >= 300:
            raise TwilioError(body.get("message") or f"Twilio answered {r.status_code}")
        return body

    def start(self, channel: str = "sms") -> dict:
        """Text (sms) or call (call) the test phone with a fresh code."""
        v = self._post("Verifications", {"To": self.phone, "Channel": channel})
        return {"sent": True, "channel": channel, "to": self.masked(), "status": v.get("status")}

    def check(self, code: str) -> bool:
        v = self._post("VerificationCheck", {"To": self.phone, "Code": (code or "").strip()})
        return v.get("status") == "approved"


class TwilioError(RuntimeError):
    pass
