from customs.inspectors.base import Context, Inspector
from customs.inspectors.claims import ClaimsInspector
from customs.inspectors.data_quality import DataQualityInspector
from customs.inspectors.identity import IdentityInspector
from customs.inspectors.pii import PIIInspector
from customs.inspectors.policy_rules import PolicyInspector
from customs.inspectors.taint import TaintInspector


def default_inspectors(judge=None) -> list[Inspector]:
    """`judge` (see customs.judge) gives borderline claims a second opinion; None keeps every check deterministic."""
    return [ClaimsInspector(judge=judge), IdentityInspector(), PolicyInspector(), TaintInspector(), PIIInspector(),
            DataQualityInspector(), MoneyInspector(), ApprovalInspector(), PublicInspector()]


from customs.inspectors.money import MoneyInspector  # noqa: E402
from customs.inspectors.approval import ApprovalInspector  # noqa: E402
from customs.inspectors.public import PublicInspector  # noqa: E402

__all__ = [
    "ApprovalInspector", "MoneyInspector", "PublicInspector",
    "ClaimsInspector", "Context", "DataQualityInspector", "IdentityInspector", "Inspector", "PIIInspector",
    "PolicyInspector", "TaintInspector", "default_inspectors",
]
