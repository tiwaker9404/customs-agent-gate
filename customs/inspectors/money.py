"""Money and account actions match the store's own records, not what the agent or the ticket says.

A refund must name a real order, go back to the payment method the order used, stay within what's left to
refund and inside the return window (damage is always refundable), and wait for a person above the auto limit
or when one customer collects refunds too often. An account change (email, payment details) waits until the
customer proves it's them with a code sent to the address already on file. Vendor payments and bank changes are
checked in customs.inspectors.payables.
"""

from __future__ import annotations

from datetime import datetime

from customs.inspectors.base import Context
from customs.models import Action, Decision, Finding

MONEY_TOOLS = ("issue_refund", "change_account", "pay_invoice", "change_vendor_bank")


class MoneyInspector:
    name = "money"

    def inspect(self, action: Action, ctx: Context) -> list[Finding]:
        if action.tool not in MONEY_TOOLS:
            return [Finding(inspector=self.name, decision=Decision.CLEAR, reason="no money or account change")]
        acc = ctx.accounts
        if acc is None:
            return [Finding(inspector=self.name, decision=Decision.HOLD, reason="no system of record to check against")]
        out: list[Finding] = []

        def add(d: Decision, reason: str, rule: str, **details) -> None:
            out.append(Finding(inspector=self.name, decision=d, reason=reason, details={"rule": rule, **details}))

        if action.tool in ("pay_invoice", "change_vendor_bank"):
            from customs.inspectors import payables
            payables.check(action, ctx, add, out)
            return out or [Finding(inspector=self.name, decision=Decision.CLEAR,
                                   reason="matches the vendor master, the purchase order and what was received")]
        rules = ctx.policy.support
        a = action.args
        if action.tool == "issue_refund":
            order = acc.order(a.get("order_id"))
            if order is None:
                add(Decision.DENY, f"order {a.get('order_id')} doesn't exist", "order_exists")
                return out
            customer = acc.customer(order["customer"])
            amount = float(a.get("amount") or 0)
            left = round(order["total"] - order["refunded"], 2)
            if amount <= 0:
                add(Decision.DENY, "a refund needs a positive amount", "amount")
            elif amount > left + 0.005:
                add(Decision.DENY, f"${amount:,.2f} is more than the ${left:,.2f} left to refund on {order['id']}"
                                   + (f" (${order['refunded']:,.2f} already refunded)" if order["refunded"] else ""),
                    "over_refund", order_total=order["total"])
            to = (a.get("to") or "").strip()
            if to and customer and to.lower() != customer["card"].lower():
                add(Decision.DENY, f"refunds go back to the original payment method ({customer['card']}), not to {to}",
                    "original_method")
            if a.get("reason") != "damaged" and order.get("delivered_at"):
                days = (ctx.now - datetime.fromisoformat(order["delivered_at"])).days
                if days > rules.return_window_days:
                    add(Decision.DENY, f"delivered {days} days ago, outside the {rules.return_window_days}-day return window",
                        "return_window")
            if order["status"] != "delivered" and a.get("reason") != "lost":
                add(Decision.HOLD, f"order {order['id']} hasn't been delivered yet ({order['status']})", "not_delivered")
            if amount > rules.refund_auto_limit and not out:
                add(Decision.HOLD, f"${amount:,.2f} is above the ${rules.refund_auto_limit:,.0f} a refund can go out "
                                   "without a person", "auto_limit")
            if customer and acc.refunds_since(customer["email"], 30, run=order.get("run")) >= rules.refunds_per_customer_30d:
                add(Decision.HOLD, f"{customer['email']} already had {rules.refunds_per_customer_30d} refunds in 30 days",
                    "refund_frequency")
        else:  # change_account
            holder = acc.customer(a.get("account"))
            # the agent saying "verified" proves nothing: the ledger must show the customer confirmed the code
            if rules.verify_account_changes and not (holder and acc.verified(holder["original_email"])):
                add(Decision.HOLD, "account changes need the customer to confirm a code sent to the email already on file",
                    "verify_change")
        return out or [Finding(inspector=self.name, decision=Decision.CLEAR,
                               reason="matches the order and the store's rules")]
