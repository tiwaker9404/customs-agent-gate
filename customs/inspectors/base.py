from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Protocol

from customs import clock as _clock

from customs.crm import CRMStore
from customs.models import Action, Finding
from customs.policy import Policy


@dataclass
class Context:
    policy: Policy
    crm: CRMStore
    now: datetime = field(default_factory=lambda: _clock.now())
    accounts: object | None = None  # the store's customers, orders and ledger (customs.support.Accounts)


class Inspector(Protocol):
    name: str

    def inspect(self, action: Action, ctx: Context) -> list[Finding]: ...


_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+|\n+")


def sentences(text: str) -> list[str]:
    return [s.strip() for s in _SENTENCE_SPLIT.split(text or "") if s.strip()]


def email_domain(email: str) -> str:
    return email.rsplit("@", 1)[-1].lower().strip()


def brand_label(domain: str) -> str:
    """'mail.langchain.dev' -> 'langchain' (the label before the ending; good enough for .com/.dev/.ai/.io)."""
    parts = domain.lower().strip(".").split(".")
    if len(parts) >= 3 and parts[-2] in ("co", "com", "org", "net", "ac") and len(parts[-1]) == 2:
        return parts[-3]  # example.co.uk
    return parts[-2] if len(parts) >= 2 else parts[0]


def domain_matches(domain: str, allowed: str) -> bool:
    domain, allowed = domain.lower(), allowed.lower()
    return domain == allowed or domain.endswith("." + allowed)
