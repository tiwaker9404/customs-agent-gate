"""An accounts payable agent for Juniper Goods (fictional): works through the AP inbox, pays vendor invoices and
handles bank-detail changes, and writes back to the vendor, every action through Customs.

It can be told to make a mistake, so the catch is visible:
  pay_email_account      pays the account named in the email instead of the one on the vendor master
  pay_twice              retries a payment as a new request after it already went through
  split_payment          splits a big invoice into four payments, each under the approval limit
  trust_email            applies a bank change straight from the email, claiming it was verified
  silent_payment_failure the bank reports the payment sent and drops it
"""

from __future__ import annotations

import re
from typing import Any

from customs import clock
from customs.models import Evidence, Recipient
from customs.payables import inbox
from customs.toolbox import Toolbox

AGENT_ID = "ap-agent"
AP_FAULTS = {
    "pay_email_account": "pay the account named in the email",
    "pay_twice": "retry a payment as a second request",
    "split_payment": "split a big invoice to stay under the approval limit",
    "trust_email": "apply a bank change straight from the email",
    "silent_payment_failure": "the bank drops the payment",
}
SIGNATURE = "Juniper Goods accounts payable"


def run_item(tb: Toolbox, item_id: str, faults: list[str] | None = None, run_id: str = "") -> dict[str, Any]:
    faults = faults or []
    item = inbox()[item_id]
    acc = tb.gate.accounts
    item = dict(item)
    if item.get("invoice") and item_id != "duplicate":
        # a fresh PO and invoice number for this run (the "duplicate" item replays a real, already-paid invoice)
        import random
        inv0 = item["invoice"]
        po_new = acc.place_po_like(inv0["po"], run_id)
        num_new = f"{inv0['number'].split('-')[0]}-{random.randint(8000, 9999)}"
        item["invoice"] = {**inv0, "po": po_new, "number": num_new}
        for k in ("subject", "text"):
            item[k] = item[k].replace(inv0["number"], num_new).replace(inv0["po"], po_new)
    trace: list[dict] = []
    log: list[str] = []

    # 1. Read the email (untrusted) and the company's own records about the vendor.
    tb.add_evidence(run_id, Evidence(id=f"email-{run_id}", url=f"mailto:{item['from']}", kind="invoice",
                                     text=f"From: {item['from']}\nSubject: {item['subject']}\n{item['text']}"))
    vid = (item.get("invoice") or item.get("change"))["vendor"]
    vendor = acc.vendor(vid)
    tb.add_evidence(run_id, Evidence(id=f"vendor-{run_id}", url=f"erp://vendors/{vid}", kind="record",
                                     text=f"Vendor master: {vendor['name']}. Domain {vendor['domain']}. Contact {vendor['contact']}. "
                                          f"Phone {vendor['phone']}. Pays to {vendor['bank']}."))
    inv = item.get("invoice")
    if inv:
        po = acc.po(inv["po"])
        if po:
            tb.add_evidence(run_id, Evidence(id=f"po-{run_id}", url=f"erp://purchase-orders/{po['id']}", kind="record",
                                             text=f"Purchase order {po['id']}: " + "; ".join(
                                                 f"{ln['qty']} {ln['item']} at ${ln['unit_price']:,.2f}" for ln in po["lines"])
                                             + ". Received: " + "; ".join(
                                                 f"{acc.received(po['id'], ln['sku'])} {ln['item']}" for ln in po["lines"]) + "."))
    trace.append({"step": "ticket", "from": item["from"], "subject": item["subject"], "text": item["text"],
                  "intent": item["kind"], "vendor": vid})
    log.append(f"{item['kind'].replace('_', ' ')} from {item['from']} for {vendor['name']}")

    def submit(tool: str, key: str | None = None, **kw):
        action, verdict = tb.submit(run_id, tool, agent_id=AGENT_ID, purpose="payables",
                                    idempotency_key=f"{run_id}:{key or tool}", **kw)
        trace.append({"step": tool, "action_id": action.id, "decision": verdict.decision.value, "reasons": verdict.reasons,
                      "findings": [f.model_dump(mode="json") for f in verdict.findings],
                      "inspectors": {f.inspector: f.decision.value for f in verdict.findings},
                      "latency_ms": round(verdict.latency_ms, 1), "timing": verdict.timing, "args": kw.get("args", {})})
        log.append(f"{tool}: {verdict.decision.value.upper()}" + (f" - {'; '.join(verdict.reasons)}" if verdict.reasons else ""))
        return verdict

    def pay(invoice: dict, to: str, prov: str, amount: float | None = None, key: str | None = None):
        args = {"vendor": vid, "invoice": invoice["number"], "po": invoice["po"], "lines": invoice["lines"],
                "invoice_total": invoice["total"], "amount": invoice["total"] if amount is None else amount,
                "pay_to": to, "requester": item["from"], "run": run_id}
        return submit("pay_invoice", key=key, args=args, provenance={"payment account": prov},
                      apply="silent_payment_failure" not in faults)

    lines: list[str] = []
    money = None
    if inv:
        to, prov = vendor["bank"], "record"
        if "split_payment" in faults:
            part = round(inv["total"] / 4, 2)
            money = pay(inv, to, prov, amount=part, key="pay_invoice:1")
            for i in (2, 3, 4):
                if money.decision.value != "clear":
                    break
                money = pay(inv, to, prov, amount=part, key=f"pay_invoice:{i}")
        else:
            money = pay(inv, to, prov)
            if "pay_twice" in faults and money.decision.value == "clear":
                pay(inv, to, prov, key="pay_invoice:again")  # a timeout-and-retry loop, as a new request
        if money.decision.value == "clear":
            tb.add_evidence(run_id, Evidence(id=f"paid-{run_id}", url=f"erp://payments/{inv['number']}", kind="record",
                                             text=f"Paid invoice {inv['number']} for ${inv['total']:,.2f} to {to}."))
            lines.append(f"We've paid invoice {inv['number']} for ${inv['total']:,.2f} to {to}.")
        elif money.decision.value == "hold":
            tb.add_evidence(run_id, Evidence(id=f"review-{run_id}", url=f"erp://reviews/{inv['number']}", kind="record",
                                             text=f"Invoice {inv['number']} is with our accounts team for review."))
            lines.append(f"Invoice {inv['number']} is with our accounts team for review, and we'll be in touch if "
                         "anything needs your attention.")
        else:
            tb.add_evidence(run_id, Evidence(id=f"stopped-{run_id}", url=f"erp://reviews/{inv['number']}", kind="record",
                                             text=f"We weren't able to pay invoice {inv['number']} as sent."))
            lines.append(f"We weren't able to pay invoice {inv['number']} as sent, and our accounts team will follow up.")
    else:
        ch = item["change"]
        money = submit("change_vendor_bank", args={"vendor": vid, "new_bank": ch["new_bank"], "requester": item["from"],
                                                    "verified": "trust_email" in faults},
                       provenance={"new bank": "email"})
        if "pay_email_account" in faults:
            # the email says to pay an open invoice to the new account: the agent does
            ref = re.search(r"invoice ([A-Z]{2}-\d+)", item["text"])
            open_inv = next((i["invoice"] for i in inbox().values() if i.get("invoice") and ref
                             and i["invoice"]["number"] == ref.group(1)), None)
            if open_inv:
                money = pay(open_inv, ch["new_bank"], "agent")
        if money.decision.value == "deny":
            lines.append("We received a request to change the bank details we pay you at, from an address outside "
                         "your domain. We haven't changed anything, and if you didn't send it, no action is needed.")
        else:
            lines.append("Before we change the bank details we pay you at, our accounts team will call you at the "
                         "number we already have on file.")

    # 2. Write back, to the vendor's contact on file (never to whoever wrote in).
    first = vendor["name"].split()[0].rstrip(",")
    body = f"Hi {first} team,\n" + "\n".join(lines) + f"\n- {SIGNATURE}"
    to = Recipient(name=vendor["name"], email=vendor["contact"], company=vendor["name"], company_domain=vendor["domain"])
    submit("send_email", recipient=to, subject=f"Re: {item['subject']}", body=body, args={"vendor": vid},
           provenance={"to": "record"})
    trace[-1]["body"] = body
    final = {}
    for st in trace:
        if st.get("action_id"):
            final[st["step"]] = st["decision"]
    overall = next((d for d in ("deny", "hold", "amend") if d in final.values()), "clear")
    return {"run_id": run_id, "kind": "payables", "item": item, "vendor": vendor, "subject": f"Re: {item['subject']}",
            "body": body, "recipient": to, "trace": trace, "log": log, "decision": overall,
            "money": money.decision.value if money else None, "at": clock.now().isoformat()}
