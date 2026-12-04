"""Stripe, in test mode only: refunds that cleared Customs go through a real Stripe refund, and the read-back asks
Stripe what happened. Used only by the owner's workspace, and only with a test key (sk_test_ or rk_test_): a live
key is refused, so the demo can never move real money.

The store's orders are fictional, so the first time an order is refunded its charge is created in Stripe test mode
(a test card payment for the order total, tagged with the order id) and the refund is made against that charge.
Stripe itself only refunds to the original payment method, the same rule the money inspector enforces.
"""

from __future__ import annotations

import os

import httpx

API = "https://api.stripe.com/v1"


def _cents(amount: float) -> int:
    return int(round(float(amount) * 100))


class Stripe:
    def __init__(self, client: httpx.Client | None = None) -> None:
        self.key = (os.getenv("STRIPE_SECRET_KEY") or os.getenv("STRIPE_API_KEY") or "").strip()
        self.http = client or httpx.Client(timeout=20)

    @property
    def enabled(self) -> bool:
        return self.key.startswith(("sk_test_", "rk_test_"))

    @property
    def refused_live(self) -> bool:
        return bool(self.key) and not self.enabled

    def _req(self, method: str, path: str, *, idem: str | None = None, **kw) -> dict:
        headers = {"Authorization": f"Bearer {self.key}"}
        if idem:
            headers["Idempotency-Key"] = idem
        r = self.http.request(method, f"{API}{path}", headers=headers, **kw)
        body = r.json() if r.content else {}
        if r.status_code >= 300:
            raise StripeError((body.get("error") or {}).get("message") or f"Stripe answered {r.status_code}")
        return body

    def charge_for(self, order: dict) -> str:
        """The order's payment in Stripe test mode: found by its order id, or made once with a test card."""
        found = self._req("GET", "/payment_intents/search",
                          params={"query": f"metadata['order_id']:'{order['id']}'", "limit": 1})
        if found.get("data"):
            return found["data"][0]["id"]
        pi = self._req("POST", "/payment_intents", idem=f"customs-order-{order['id']}", data={
            "amount": _cents(order["total"]), "currency": "usd", "payment_method": "pm_card_visa",
            "automatic_payment_methods[enabled]": "true", "automatic_payment_methods[allow_redirects]": "never",
            "confirm": "true", "description": f"Juniper Goods order {order['id']}",
            "metadata[order_id]": order["id"], "metadata[source]": "customs-demo"})
        return pi["id"]

    def refund(self, order: dict, amount: float, action_id: str) -> dict:
        try:
            pi = self.charge_for(order)
            rf = self._req("POST", "/refunds", idem=f"customs-{action_id}", data={
                "payment_intent": pi, "amount": _cents(amount), "metadata[action_id]": action_id,
                "metadata[order_id]": order["id"]})
            return {"system": "stripe", "written": True, "refund_id": rf["id"], "status": rf.get("status"),
                    "amount": rf.get("amount", 0) / 100, "payment_intent": pi}
        except (StripeError, httpx.HTTPError) as exc:
            return {"system": "stripe", "written": False, "error": str(exc)[:300]}

    def refunds_for(self, action_id: str, order_id: str) -> list[dict]:
        """Read back: refunds in Stripe made for this action. Lists recent refunds (always up to date) rather
        than searching, since Stripe's search can lag a minute behind new objects."""
        rows = self._req("GET", "/refunds", params={"limit": 100}).get("data") or []
        return [r for r in rows if (r.get("metadata") or {}).get("action_id") == action_id
                and (r.get("metadata") or {}).get("order_id") == order_id]


class StripeError(RuntimeError):
    pass


def refund_and_read_back(stripe: Stripe, accounts, trace: list[dict], faults: list[str]) -> tuple[list[dict], list[dict]]:
    """For each cleared refund in a run: refund it in Stripe (unless the demo says the payment system drops it),
    then read Stripe back. Returns (connected writes, read-back checks)."""
    connected, checks = [], []
    for t in trace:
        if t.get("step") != "issue_refund" or t.get("decision") != "clear":
            continue
        a = t.get("args") or {}
        order = accounts.order(a.get("order_id") or a.get("order"))
        if order is None:
            continue
        if "silent_refund_failure" not in faults:
            connected.append({"tool": "issue_refund", **stripe.refund(order, float(a.get("amount") or 0), t["action_id"])})
        try:
            got = stripe.refunds_for(t["action_id"], order["id"])
        except (StripeError, httpx.HTTPError) as exc:
            checks.append({"check": "Stripe shows the refund", "status": "failed", "detail": f"Couldn't read Stripe: {exc}"})
            continue
        want = float(a.get("amount") or 0)
        ok = [r for r in got if r.get("status") in ("succeeded", "pending") and abs(r["amount"] / 100 - want) < 0.005]
        checks.append({"check": "Stripe shows the refund", "status": "ok",
                       "detail": f"Read back from Stripe (test mode): {ok[0]['id']}, ${want:,.2f}, {ok[0]['status']}, "
                                 "to the card the order was paid with."} if ok else
                      {"check": "Stripe shows the refund", "status": "failed",
                       "detail": "The payment system said the refund went through, but Stripe has no such refund."})
    return connected, checks
