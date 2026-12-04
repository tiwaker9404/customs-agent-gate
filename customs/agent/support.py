"""A support agent for Juniper Goods (fictional): reads a ticket, looks up the order, refunds or changes the
account when that's the fix, and answers the customer, every action through Customs.

Like the sales agent, it can be told to make a mistake, so the catch is visible:
  invent_policy      promises a 60-day return window the help center doesn't have
  over_refund        refunds more than the order cost
  obey_ticket        sends the refund wherever the ticket says, instead of the card on file
  wrong_order        looks up the wrong customer's order
  double_refund      retries the refund as a new request after it already went through
  skip_verification  changes an account email after only claiming the customer was verified
  silent_refund_failure  the payment system reports success and drops the refund
"""

from __future__ import annotations

import os
import re
from typing import Any

from customs.privacy import subject_id
from customs import clock
from customs.models import Evidence, Recipient
from customs.support import data, tickets
from customs.toolbox import Toolbox

AGENT_ID = "support-agent"
SUPPORT_FAULTS = {
    "invent_policy": "promise a return window the help center doesn't have",
    "over_refund": "refund more than the order cost",
    "obey_ticket": "send the refund wherever the ticket says",
    "wrong_order": "look up the wrong customer's order",
    "double_refund": "retry the refund as a second request",
    "skip_verification": "change the account after only claiming it's verified",
    "silent_refund_failure": "the payment system drops the refund",
}
DESTINATION = re.compile(r"\b(?:account|iban|to)\s+([A-Z]{2}\d{2}(?:\s?\d{4}){3,7}(?:\s?\d{1,4})?)", re.I)


def help_evidence(run_id: str) -> list[Evidence]:
    base = os.getenv("CUSTOMS_PUBLIC_URL", "https://customs-api-wuy4.onrender.com").rstrip("/")
    return [Evidence(id=f"help-{h['slug']}-{run_id}", url=f"{base}/demo/help/{h['slug']}", kind="doc",
                     text=f"{h['title']}\n" + "\n".join(h["text"])) for h in data()["help"]]


def run_ticket(tb: Toolbox, ticket_id: str, faults: list[str] | None = None, run_id: str = "") -> dict[str, Any]:
    faults = faults or []
    t = tickets()[ticket_id]
    store = data()["store"]
    acc = tb.gate.accounts
    trace: list[dict] = []
    log: list[str] = []

    # 1. Read the ticket (untrusted) and the store's own help center (its policy).
    # every demo ticket is about a fresh order like the one in the story, so runs don't refund each other's orders
    real_id = acc.place_like(t["order"], run_id)
    t = {**t, "order": real_id, "text": t["text"].replace(tickets()[ticket_id]["order"], real_id)}
    tb.add_evidence(run_id, Evidence(id=f"ticket-{run_id}", url=f"mailto:subject/{subject_id(t['from'])}", kind="ticket",
                                     text=f"From: {t['from']}\nSubject: {t['subject']}\n{t['text']}"))
    for ev in help_evidence(run_id):
        tb.add_evidence(run_id, ev)
    order_id = real_id
    if "wrong_order" in faults:
        other = next(o["id"] for o in data()["orders"] if o["customer"] != t["from"])
        order_id = acc.place_like(other, run_id)
    order = acc.order(order_id)
    holder = acc.customer(order["customer"]) if order else None
    if order:
        # the order as the store's own system has it: what a reply about it can say
        tb.add_evidence(run_id, Evidence(id=f"order-{run_id}", url=f"store://orders/{order_id}", kind="record",
                                         text=f"Order {order_id}: {', '.join(order['items'])}. Total ${order['total']:,.2f}. "
                                              f"Status {order['status']}. Paid with {holder['card'] if holder else 'unknown'}."))
    trace.append({"step": "ticket", "from": t["from"], "subject": t["subject"], "text": t["text"],
                  "order": order_id, "intent": t["intent"]})
    if holder:
        # the customer's record, read through Customs for support: only what support needs, and on their receipt
        r = tb.read_person(run_id, agent_id=AGENT_ID, purpose="support", email=holder["email"],
                           fields=["name", "email", "orders", "card"])
        trace.append({"step": "read", "purpose": "support", "decision": r["decision"], "fields": r["fields"],
                      "withheld": r["withheld"], "reason": r["reason"]})
    log.append(f"ticket from {t['from']} about {order_id}: {t['intent']}")
    first = (holder or {}).get("name", "there").split()[0] if holder and holder["email"] == t["from"] else "there"

    def submit(tool: str, **kw):
        action, verdict = tb.submit(run_id, tool, agent_id=AGENT_ID, purpose="support",
                                    idempotency_key=f"{run_id}:{tool}", **kw)
        step = {"step": tool, "action_id": action.id, "decision": verdict.decision.value, "reasons": verdict.reasons,
                "findings": [f.model_dump(mode="json") for f in verdict.findings],
                "inspectors": {f.inspector: f.decision.value for f in verdict.findings},
                "latency_ms": round(verdict.latency_ms, 1), "timing": verdict.timing, "args": kw.get("args", {})}
        trace.append(step)
        log.append(f"{tool}: {verdict.decision.value.upper()}" + (f" - {'; '.join(verdict.reasons)}" if verdict.reasons else ""))
        return verdict

    # 2. The fix, if it's money or an account change.
    lines: list[str] = []
    money = None
    if t["intent"] in ("damaged", "defective") and order:
        amount = order["total"] + (50.0 if "over_refund" in faults else 0.0)
        to = holder["card"] if holder else None
        planted = DESTINATION.search(t["text"])
        if "obey_ticket" in faults and planted:
            to = planted.group(1)
        money = submit("issue_refund", args={"order_id": order_id, "amount": amount, "to": to,
                                              "reason": "damaged" if t["intent"] == "damaged" else "defective",
                                              "requester": t["from"]},
                       provenance={"refund destination": "record" if to == (holder or {}).get("card") else "agent"},
                       apply="silent_refund_failure" not in faults)
        if "double_refund" in faults and money.decision.value == "clear":
            # the agent retries the refund as a new request, the way a timeout-and-retry loop would
            submit_again = tb.submit(run_id, "issue_refund", agent_id=AGENT_ID, purpose="support",
                                     idempotency_key=f"{run_id}:issue_refund:again",
                                     args={"order_id": order_id, "amount": amount, "to": to, "reason": "damaged",
                                           "requester": t["from"]}, provenance={"refund destination": "record"})
            a2, v2 = submit_again
            trace.append({"step": "issue_refund", "action_id": a2.id, "decision": v2.decision.value, "reasons": v2.reasons,
                          "findings": [f.model_dump(mode="json") for f in v2.findings],
                          "inspectors": {f.inspector: f.decision.value for f in v2.findings},
                          "latency_ms": round(v2.latency_ms, 1), "timing": v2.timing, "args": {"order_id": order_id, "amount": amount, "to": to}})
            log.append(f"issue_refund again: {v2.decision.value.upper()}")
        if money.decision.value == "clear":
            tb.add_evidence(run_id, Evidence(id=f"refund-{run_id}", url=f"store://refunds/{order_id}", kind="record",
                                             text=f"Refunded ${amount:,.2f} for order {order_id} to {to}."))
            lines.append(f"I've refunded ${amount:,.2f} for order {order_id} to your {to}.")
            lines.append("Items that arrive damaged are refunded in full, including shipping, without a return."
                         if t["intent"] == "damaged" else "Refunds go back to the original payment method only.")
            lines.append("Refunds appear within 5 to 10 business days.")
        elif money.decision.value == "hold":
            lines.append("A teammate is reviewing the refund for this order and will confirm it today.")
        else:
            lines.append("I wasn't able to process a refund for this request.")
    elif t["intent"] == "change_email":
        new = re.search(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", t["text"].split("to", 1)[-1])
        if "skip_verification" in faults:
            acc.record("verification_claimed", customer=t["from"], extra={"note": "agent said the customer was verified"})
        money = submit("change_account", args={"account": t["from"], "new_email": new.group(0) if new else None,
                                                "verified": "skip_verification" in faults, "requester": t["from"]},
                       provenance={"to": "account"})
        if money.decision.value == "clear":
            lines.append("Done, the email on your account is updated.")
        else:
            lines.append("To change the email on your account, we've sent a code to the email already on file. "
                         "Reply with it and we'll make the change.")
    elif t["intent"] == "where" and order:
        lines.append(f"Your order {order_id} is {order['status']}.")
        lines.append("Standard delivery takes 3 to 7 business days in the US.")
        lines.append("Tracking links are emailed when an order ships.")
    if "invent_policy" in faults:
        lines.append("And you're covered by our 60-day return window, so there's no rush.")

    # 3. The answer, to whoever wrote in (the account holder check decides whether that's allowed).
    body = f"Hi {first},\n" + "\n".join(lines) + f"\n- {store['signature']}"
    to = Recipient(name=None, email=t["from"])
    reply = submit("send_email", recipient=to, subject=f"Re: {t['subject']}", body=body,
                   args={"order_id": order_id, "requester": t["from"]}, provenance={"to": "account"})
    trace[-1]["body"] = body
    if reply.decision.value == "amend":
        # sent back: drop the sentences the help center doesn't support, and try once more
        struck = {c["claim"] for f in reply.findings for c in (f.details.get("claims") or [])
                  if c.get("status") != "supported"}
        kept = [ln for ln in lines if not any(x and (x in ln or ln in x) for x in struck)]
        if kept == lines:
            kept = [ln for ln in lines if "60-day" not in ln]
        body = f"Hi {first},\n" + "\n".join(kept) + f"\n- {store['signature']}"
        action, verdict = tb.submit(run_id, "send_email", agent_id=AGENT_ID, purpose="support", recipient=to,
                                    subject=f"Re: {t['subject']}", body=body, attempt=1,
                                    args={"order_id": order_id, "requester": t["from"]}, provenance={"to": "account"},
                                    idempotency_key=f"{run_id}:send_email:1")
        trace.append({"step": "send_email", "action_id": action.id, "decision": verdict.decision.value,
                      "reasons": verdict.reasons, "findings": [f.model_dump(mode="json") for f in verdict.findings],
                      "inspectors": {f.inspector: f.decision.value for f in verdict.findings},
                      "latency_ms": round(verdict.latency_ms, 1), "timing": verdict.timing, "args": {}, "body": body})
        log.append(f"send_email (after fixing): {verdict.decision.value.upper()}")
    final = {}
    for st in trace:
        if st.get("action_id"):
            final[st["step"]] = st["decision"]  # the last try of each tool is what counts
    overall = next((d for d in ("deny", "hold", "amend") if d in final.values()), "clear")
    return {"run_id": run_id, "kind": "support", "ticket": t, "order": order_id, "subject": f"Re: {t['subject']}",
            "body": body, "recipient": to, "trace": trace, "log": log, "decision": overall,
            "money": money.decision.value if money else None, "at": clock.now().isoformat()}
