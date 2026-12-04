"""Two-person approval: some actions need more than one person to say yes, whatever else they pass.

The rules live in the policy (`approvals:`), so a company decides which tools and amounts need two people; the
review queue then won't carry the action out until that many different people approve it, none of them the
person or agent who asked for it.
"""

from __future__ import annotations

from customs.inspectors.base import Context
from customs.models import Action, Decision, Finding


def amount_of(action: Action) -> float:
    """The amount a rule's `over` compares with: the payment, or the whole invoice it pays (so splitting a
    payment into pieces doesn't dodge the rule)."""
    a = action.args
    vals = [a.get(k) for k in ("amount", "invoice_total")]
    return max((float(v) for v in vals if isinstance(v, (int, float)) or (isinstance(v, str) and v.replace(".", "", 1).isdigit())),
               default=0.0)


def required(action: Action, policy) -> tuple[int, str]:
    need, why = 1, ""
    for r in policy.approvals:
        if r.tool != action.tool or (r.over is not None and amount_of(action) < r.over):
            continue
        if r.approvers > need:
            need, why = r.approvers, r.reason or f"{action.tool} rule"
    return need, why


class ApprovalInspector:
    name = "approval"

    def inspect(self, action: Action, ctx: Context) -> list[Finding]:
        need, why = required(action, ctx.policy)
        if need <= 1:
            return [Finding(inspector=self.name, decision=Decision.CLEAR, reason="no approval rule applies")]
        return [Finding(inspector=self.name, decision=Decision.HOLD,
                        reason=f"needs {need} different people to approve: {why}",
                        details={"rule": "two_person" if need == 2 else "n_person", "approvers": need})]
