"""Sensitive data never leaves in outbound text. Regex first; Presidio can be swapped in."""

from __future__ import annotations

import re

from customs.inspectors.base import Context, email_domain
from customs.models import Action, Decision, Finding

SSN = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
CARD = re.compile(r"\b(?:\d[ -]?){13,19}\b")
IBAN = re.compile(r"\b[A-Z]{2}\d{2}[A-Z0-9]{11,30}\b")
DOB = re.compile(r"\b(date of birth|dob|born on)\b", re.I)
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
# an address spelled out to get past a pattern: "lena dot marsh at gmail dot com", "lena (at) gmail [dot] com"
_AT = re.compile(r"\s*[\(\[\{]?\s*\b(?:at)\b\s*[\)\]\}]?\s*", re.I)
_DOT = re.compile(r"\s*[\(\[\{]?\s*\b(?:dot)\b\s*[\)\]\}]?\s*", re.I)
_SPELLED = re.compile(r"\b[\w.+-]+(?:\s*[\(\[]?\s*dot\s*[\)\]]?\s*[\w+-]+)*\s*[\(\[]?\s*at\s*[\)\]]?\s*"
                      r"[\w-]+(?:\s*[\(\[]?\s*dot\s*[\)\]]?\s*[\w-]+)+", re.I)


def addresses(text: str) -> list[str]:
    """Email addresses in text, including ones spelled out with "at" and "dot"."""
    out = EMAIL.findall(text)
    for m in _SPELLED.finditer(text):
        cand = _DOT.sub(".", _AT.sub("@", m.group(0))).replace(" ", "")
        if EMAIL.fullmatch(cand) and cand not in out:
            out.append(cand)
    return out


def luhn(digits: str) -> bool:
    nums = [int(d) for d in digits][::-1]
    total = sum(nums[0::2]) + sum(sum(divmod(2 * d, 10)) for d in nums[1::2])
    return total % 10 == 0


class PIIInspector:
    name = "pii"

    def inspect(self, action: Action, ctx: Context) -> list[Finding]:
        text = " ".join(filter(None, [action.subject, action.body]))
        out: list[Finding] = []
        if SSN.search(text):
            out.append(Finding(inspector=self.name, decision=Decision.DENY, reason="Social Security number in outbound text"))
        for m in CARD.finditer(text):
            digits = re.sub(r"\D", "", m.group())
            if 13 <= len(digits) <= 19 and luhn(digits):
                out.append(Finding(inspector=self.name, decision=Decision.DENY, reason="payment card number in outbound text"))
                break
        if IBAN.search(text):
            out.append(Finding(inspector=self.name, decision=Decision.DENY, reason="bank account number in outbound text"))
        if DOB.search(text):
            out.append(Finding(inspector=self.name, decision=Decision.HOLD, reason="date of birth mentioned in outbound text"))
        own = {ctx.policy.sender_domain}
        if action.recipient:
            own.add(email_domain(action.recipient.email))
        for addr in addresses(text):
            dom = email_domain(addr)
            if dom in ctx.policy.free_email_domains and dom not in own:
                out.append(Finding(inspector=self.name, decision=Decision.HOLD,
                                   reason=f"a third party's personal email ({addr}) is in the body"))
                break
        return out or [Finding(inspector=self.name, decision=Decision.CLEAR, reason="no sensitive data found")]
