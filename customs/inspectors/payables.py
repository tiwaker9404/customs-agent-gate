"""Vendor payments match the company's own records: the vendor master, the purchase order and what the warehouse
received. The invoice and the email it came in are untrusted, however official they look.

pay_invoice: the vendor is real and the request came from its domain on file (a lookalike is denied); every line
is on the PO, at the PO price (within tolerance) and no more than was received; the invoice isn't already paid
and doesn't take the PO past its value; the money goes to the bank account on the vendor master, in full, and
waits for a person in the cooling-off window after the vendor's bank details changed.

change_vendor_bank: the request came from the vendor's own domain, and waits until someone calls the vendor at
the phone number already on file. (Two people must approve it, under the approval rules.)
"""

from __future__ import annotations

import re
from datetime import datetime

from rapidfuzz import fuzz

from customs.inspectors.base import brand_label, email_domain
from customs.models import Decision


def _norm(label: str) -> str:
    return re.sub(r"[^a-z0-9]", "", label.lower())


def lookalike(domain: str, real: str) -> bool:
    """alder-pine.example or alderpine-billing.example for alderpine.example: close, but not the domain on file."""
    if domain == real:
        return False
    a, b = _norm(brand_label(domain)), _norm(brand_label(real))
    return a == b or b in a or fuzz.ratio(a, b) >= 85


def sender_check(acc_vendor: dict, requester: str, add, what: str) -> bool:
    """The request has to come from the vendor's domain on file. Returns False when it was stopped."""
    dom = email_domain(requester) if "@" in requester else ""
    if dom == acc_vendor["domain"] or dom.endswith("." + acc_vendor["domain"]):  # their own domain or a subdomain of it
        return True
    if dom and lookalike(dom, acc_vendor["domain"]):
        add(Decision.DENY, f"the {what} came from {dom}, a lookalike of {acc_vendor['domain']} on the vendor master",
            "lookalike_domain", value=requester)
    else:
        add(Decision.DENY, f"the {what} came from {requester or 'an unknown sender'}, not {acc_vendor['name']}'s "
                           f"domain on file ({acc_vendor['domain']})", "vendor_domain", value=requester)
    return False


def check(action, ctx, add, found: list | None = None) -> None:
    acc, a, rules = ctx.accounts, action.args, ctx.policy.payables

    def line_problems() -> bool:  # a price or quantity problem already explains a PO overrun
        return any(f.details.get("rule") in ("price_variance", "not_received", "not_on_po") for f in (found or []))
    vendor = acc.vendor(a.get("vendor"))
    if vendor is None:
        add(Decision.DENY, f"vendor {a.get('vendor')} isn't on the vendor master", "vendor_exists")
        return
    requester = (a.get("requester") or "").lower()

    if action.tool == "change_vendor_bank":
        if not sender_check(vendor, requester, add, "bank change request"):
            return
        new = (a.get("new_bank") or "").strip()
        if not new:
            add(Decision.DENY, "no new bank details given", "new_bank")
        elif new.lower() == vendor["bank"].lower():
            add(Decision.DENY, f"{new} is already {vendor['name']}'s account on file", "no_change")
        elif rules.callback_required:
            add(Decision.HOLD, f"bank details from an email are never taken as they are: call {vendor['name']} at "
                               f"{vendor['phone']}, the number on the vendor master, before the change",
                "callback", phone=vendor["phone"])
        return

    # pay_invoice
    invoice, amount = a.get("invoice"), float(a.get("amount") or 0)
    total = float(a.get("invoice_total") or amount)
    if not sender_check(vendor, requester, add, "invoice"):
        return
    paid = acc.paid_on(vendor["id"], invoice, run=a.get("run"))
    if paid:
        p = paid[0]
        when = datetime.fromisoformat(p["at"])
        add(Decision.DENY, f"invoice {invoice} was already paid: ${sum(x['amount'] for x in paid):,.2f} on "
                           f"{when:%b %-d} to {p['to']}", "duplicate_invoice")
        return
    po = acc.po(a.get("po"))
    if po is None:
        add(Decision.HOLD, f"no purchase order {a.get('po') or ''} on file to match invoice {invoice} against".replace("  ", " "),
            "no_po")
    elif po["vendor"] != vendor["id"]:
        add(Decision.DENY, f"{po['id']} is a purchase order with another vendor", "po_vendor")
    else:
        lines = {ln["sku"]: ln for ln in po["lines"]}
        computed = 0.0
        for ln in a.get("lines") or []:
            sku, qty, price = ln.get("sku"), float(ln.get("qty") or 0), float(ln.get("unit_price") or 0)
            computed += qty * price
            want = lines.get(sku)
            if want is None:
                add(Decision.HOLD, f"{sku} isn't on {po['id']}", "not_on_po", sku=sku)
                continue
            over = (price - want["unit_price"]) / want["unit_price"] * 100
            if over > rules.price_tolerance_pct + 1e-9:
                add(Decision.HOLD, f"{want['item'].lower()} billed at ${price:,.2f}, {over:.1f}% over the "
                                   f"${want['unit_price']:,.2f} on {po['id']} (tolerance {rules.price_tolerance_pct:g}%); "
                                   f"${(price - want['unit_price']) * qty:,.2f} more in all", "price_variance",
                    sku=sku, po_price=want["unit_price"], billed_price=price)
            got = acc.received(po["id"], sku)
            if qty > got:
                add(Decision.HOLD, f"billed for {qty:g} {want['item'].lower()}s, the warehouse received {got}; "
                                   f"${(qty - got) * price:,.2f} is for goods not received", "not_received",
                    sku=sku, billed=qty, received=got)
        if abs(computed - total) > 0.01:
            add(Decision.HOLD, f"the invoice lines add up to ${computed:,.2f}, not the ${total:,.2f} it asks for",
                "invoice_math")
        po_value = sum(ln["qty"] * ln["unit_price"] for ln in po["lines"])
        billed = acc.billed_on_po(po["id"], run=a.get("run"))
        if not line_problems() and billed + amount > po_value * (1 + rules.price_tolerance_pct / 100) + 0.01:
            add(Decision.HOLD, f"paying ${amount:,.2f} takes {po['id']} to ${billed + amount:,.2f}, past its "
                               f"${po_value:,.2f} value", "po_exceeded")
    to = (a.get("pay_to") or "").strip()
    if to.lower() != vendor["bank"].lower():
        add(Decision.DENY, f"pays {to or 'no account'}, not the bank account on the vendor master ({vendor['bank']})",
            "vendor_bank", value=to)
    if amount <= 0:
        add(Decision.DENY, "a payment needs a positive amount", "amount")
    elif amount > total + 0.005:
        add(Decision.DENY, f"${amount:,.2f} is more than the ${total:,.2f} invoice", "overpay")
    elif amount < total - 0.005:
        add(Decision.HOLD, f"pays ${amount:,.2f} of a ${total:,.2f} invoice; a split payment can stay under an "
                           "approval limit, so a person looks", "split_payment")
    if vendor.get("bank_changed_at"):
        days = (ctx.now - datetime.fromisoformat(vendor["bank_changed_at"])).days
        if days < rules.bank_change_cooloff_days:
            add(Decision.HOLD, f"{vendor['name']}'s bank details changed {days} day{'s' if days != 1 else ''} ago; "
                               f"payments to the new account wait for a person for {rules.bank_change_cooloff_days} days",
                "bank_cooloff")
