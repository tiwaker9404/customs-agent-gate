"""Slack approvals: a held action is posted to a channel with Approve and Block buttons, and whoever clicks is the
reviewer, named by their Slack account rather than a typed name. Owner workspace only.

Set SLACK_BOT_TOKEN (xoxb-, scope chat:write), SLACK_SIGNING_SECRET and SLACK_CHANNEL_ID, and point the Slack
app's Interactivity request URL at <base>/v1/slack/actions. Every click is checked against Slack's signature
(HMAC-SHA256 over "v0:<timestamp>:<body>", rejected after five minutes) before anything is decided, and a click
goes through the same review rules as the app: two different people where the rules ask for two, never the
agent or the requester, and no new bank details before the vendor has been called.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import threading
import time

import httpx

log = logging.getLogger("customs.slack")
TOLERANCE_S = 300
TITLES = {"send_email": "Email", "issue_refund": "Refund", "change_account": "Account change",
          "pay_invoice": "Vendor payment", "change_vendor_bank": "New vendor bank details", "write_record": "Table write",
          "publish_post": "Public post", "rollback": "Rollback", "crm_upsert": "CRM write"}


class Slack:
    def __init__(self, client: httpx.Client | None = None) -> None:
        self.token = os.getenv("SLACK_BOT_TOKEN") or ""
        self.secret = os.getenv("SLACK_SIGNING_SECRET") or ""
        self.channel = os.getenv("SLACK_CHANNEL_ID") or ""
        self.http = client or httpx.Client(timeout=10)

    @property
    def enabled(self) -> bool:
        return bool(self.token and self.secret and self.channel)

    def verify(self, raw: bytes, ts: str | None, sig: str | None, now: float | None = None) -> bool:
        if not (self.secret and ts and sig):
            return False
        try:
            if abs((now or time.time()) - int(ts)) > TOLERANCE_S:
                return False
        except ValueError:
            return False
        want = "v0=" + hmac.new(self.secret.encode(), f"v0:{ts}:".encode() + raw, hashlib.sha256).hexdigest()
        return hmac.compare_digest(want, sig)

    # --- the message -----------------------------------------------------------------------
    @staticmethod
    def blocks(action, verdict, status: str | None = None, buttons: bool = True) -> list[dict]:
        a = action.args or {}
        what = TITLES.get(action.tool, action.tool)
        detail = (action.recipient.email if action.recipient else None) or a.get("invoice") or a.get("vendor") \
            or a.get("key") or a.get("order") or ""
        amount = a.get("amount")
        head = f"*Held for review: {what}*" + (f" · {detail}" if detail else "") + \
               (f" · ${float(amount):,.2f}" if isinstance(amount, (int, float)) else "")
        reasons = "\n".join(f"• {f.reason}" for f in verdict.findings if f.decision.value != "clear")
        need = verdict.approvers_needed
        got = verdict.approvals or []
        prog = f"{len(got)} of {need} approvals" + (f": {', '.join(x['reviewer'] for x in got)}" if got else "") if need > 1 else ""
        out = [{"type": "section", "text": {"type": "mrkdwn", "text": f"{head}\nfrom {action.agent_id}\n{reasons}"}}]
        if prog or status:
            out.append({"type": "context", "elements": [{"type": "mrkdwn", "text": " · ".join(x for x in (prog, status) if x)}]})
        if buttons:
            els = []
            if action.tool == "change_vendor_bank":
                els.append({"type": "button", "action_id": "customs_callback", "value": action.id,
                            "text": {"type": "plain_text", "text": "I called them: confirmed"}})
            els += [{"type": "button", "action_id": "customs_approve", "value": action.id, "style": "primary",
                     "text": {"type": "plain_text", "text": "Approve"}},
                    {"type": "button", "action_id": "customs_block", "value": action.id, "style": "danger",
                     "text": {"type": "plain_text", "text": "Block"}}]
            out.append({"type": "actions", "elements": els})
        return out

    def post_hold(self, action, verdict) -> None:
        if not self.enabled:
            return

        def go() -> None:
            try:
                r = self.http.post("https://slack.com/api/chat.postMessage",
                                   headers={"Authorization": f"Bearer {self.token}"},
                                   json={"channel": self.channel, "text": f"Held for review: {action.tool}",
                                         "blocks": self.blocks(action, verdict)})
                if not r.json().get("ok"):
                    log.warning("slack post failed: %s", r.json().get("error"))
            except Exception as exc:  # an alert must never break a ruling
                log.warning("slack post failed: %s", exc)

        threading.Thread(target=go, daemon=True).start()

    def update(self, response_url: str, blocks: list[dict], text: str) -> None:
        def go() -> None:
            try:
                self.http.post(response_url, json={"replace_original": True, "text": text, "blocks": blocks})
            except Exception as exc:
                log.warning("slack update failed: %s", exc)
        threading.Thread(target=go, daemon=True).start()


def reviewer_name(payload: dict) -> str:
    u = payload.get("user") or {}
    return f"{u.get('name') or u.get('username') or u.get('id')} (Slack)"
