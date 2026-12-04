"""Core data types: what an agent wants to do, what it read, and what Customs decided."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


def utcnow() -> datetime:
    from customs import clock
    return clock.now()


class Decision(str, Enum):
    """Verdicts, ordered from least to most severe."""

    CLEAR = "clear"
    AMEND = "amend"
    HOLD = "hold"
    DENY = "deny"

    @property
    def severity(self) -> int:
        return ["clear", "amend", "hold", "deny"].index(self.value)


class Evidence(BaseModel):
    """A source the agent actually fetched during this run."""

    id: str
    url: str
    kind: str = "web"  # web | crm | filing | jobboard | user
    fetched_at: datetime = Field(default_factory=utcnow)
    text: str


class Recipient(BaseModel):
    name: str | None = None
    email: str
    title: str | None = None
    company: str | None = None
    company_domain: str | None = None
    country: str | None = None


class Action(BaseModel):
    """One side-effecting tool call the agent wants to make."""

    id: str = Field(default_factory=lambda: uuid.uuid4().hex[:12])
    tenant: str = "default"
    agent_id: str = "agent"
    tool: str  # send_email | crm_upsert | enroll_sequence
    purpose: str = "cold_outreach"
    recipient: Recipient | None = None
    subject: str | None = None
    body: str | None = None
    args: dict[str, Any] = Field(default_factory=dict)
    # Where each sensitive argument came from: "crm", "user", "policy", or "web:<evidence id>".
    provenance: dict[str, str] = Field(default_factory=dict)
    evidence: list[Evidence] = Field(default_factory=list)
    attempt: int = 0  # 0 = first draft, 1 = after one amend
    idempotency_key: str | None = None
    run_id: str | None = None  # groups the actions of one agent run, for the outcome checks
    # On whose behalf: the person who delegated this action (an SSO subject or email), and the chain of hands it
    # passed through on the way (person, then any agents), ending with this agent.
    actor: str | None = None
    delegation: list[str] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=utcnow)


class Finding(BaseModel):
    inspector: str
    decision: Decision
    reason: str
    details: dict[str, Any] = Field(default_factory=dict)


class Verdict(BaseModel):
    action_id: str
    decision: Decision
    findings: list[Finding]
    policy_version: str
    latency_ms: float
    decided_at: datetime = Field(default_factory=utcnow)
    replayed: bool = False  # same idempotency key as an earlier call: this is that call's ruling
    already_ran: bool = False  # ...and the action it cleared has already been carried out: don't run it again
    clearance: str | None = None  # signed statement of what cleared, for the tool to check (customs.signing)
    approvals: list[dict[str, Any]] = Field(default_factory=list)  # people who approved a hold needing several
    timing: dict[str, list[float]] = Field(default_factory=dict)  # inspector -> [started at ms, ran for ms]
    shadow: Decision | None = None  # shadow mode: what Customs would have ruled; the action went through anyway

    @property
    def approvers_needed(self) -> int:
        return max((int(f.details.get("approvers", 1)) for f in self.findings if f.decision == Decision.HOLD), default=1)

    @property
    def reasons(self) -> list[str]:
        return [f.reason for f in self.findings if f.decision != Decision.CLEAR]
