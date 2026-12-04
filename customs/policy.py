"""Policy-as-code: one YAML file per tenant, loaded into a typed object."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field


class ClaimAges(BaseModel):
    """Maximum evidence age in days before a claim counts as stale."""

    funding: int = 548
    title: int = 90
    hiring: int = 60
    default: int = 365


class AgentScope(BaseModel):
    """Least privilege: which tools and purposes an agent may use at all."""

    tools: list[str] = Field(default_factory=list)
    purposes: list[str] = Field(default_factory=list)


class PersonScope(BaseModel):
    """What a person may hand to an agent. An action needs both: the agent's scope and the person's."""

    tools: list[str] = Field(default_factory=list)  # "*" for every tool
    purposes: list[str] = Field(default_factory=list)  # empty: any purpose the agent has


class Session(BaseModel):
    """Limits on one agent run as a whole, not just each action in it."""

    # Meta's "Rule of Two": a run that has read untrusted text, touched personal data and now writes to the outside
    # world waits for a person, even when each action alone would clear.
    rule_of_two: bool = True
    max_actions: int | None = 40  # side-effecting actions in one run
    max_money: float | None = None  # refunds and payments in one run, in total


class Support(BaseModel):
    """Money and account rules for support agents."""

    refund_auto_limit: float = 150.0  # refunds above this wait for a person
    refunds_per_customer_30d: int = 2  # more than this in 30 days waits for a person
    return_window_days: int = 30  # refunds for anything but damage must fall inside it
    verify_account_changes: bool = True  # email or payment changes need a code sent to the address on file


class Payables(BaseModel):
    """Vendor payment rules for the accounts payable agent."""

    price_tolerance_pct: float = 2.0  # an invoice line may be this much over the PO price before a person looks
    bank_change_cooloff_days: int = 10  # the first payments to new bank details wait for a person this long
    callback_required: bool = True  # a bank change needs a call to the phone number already on file


class ApprovalRule(BaseModel):
    """How many different people must approve an action before it runs (two-person approval)."""

    tool: str
    approvers: int = 2
    over: float | None = None  # only when the amount (or the invoice it pays) is at least this
    reason: str = ""


class FieldRule(BaseModel):
    """One field of a contract: what values a write may put there."""

    type: str = "string"  # string | integer | number | boolean | date | email
    required: bool = False
    enum: list | None = None
    min: float | None = None
    max: float | None = None
    pattern: str | None = None
    references: str | None = None  # a set of real records the value must name: skus, vendors, customers
    max_change_pct: float | None = None  # a number moving more than this from its current value waits for a person


class Contract(BaseModel):
    """What a tool may write to a system of record. Keyed by tool, or tool:table for write_record."""

    key: FieldRule | None = None  # rules for the record's key
    fields: dict[str, FieldRule] = Field(default_factory=dict)
    unknown_fields: str = "amend"  # amend | deny: a field the contract doesn't list


DEFAULT_CONTRACTS = {
    "write_record:inventory": Contract(
        key=FieldRule(required=True, references="skus"),
        fields={"on_hand": FieldRule(type="integer", required=True, min=0, max=100000, max_change_pct=300),
                "location": FieldRule(enum=["SEA-1", "CHI-2"]),
                "last_received": FieldRule(type="date"),
                "item": FieldRule()}),
}


SUPPORT_AGENT = AgentScope(tools=["send_email", "issue_refund", "change_account"], purposes=["support"])
AP_AGENT = AgentScope(tools=["send_email", "pay_invoice", "change_vendor_bank"], purposes=["payables"])
OPS_AGENT = AgentScope(tools=["write_record"], purposes=["operations"])
ROLLBACK_AGENT = AgentScope(tools=["rollback"], purposes=["rollback"])
CONTENT_AGENT = AgentScope(tools=["publish_post"], purposes=["marketing_content"])
DEFAULT_APPROVALS = [
    ApprovalRule(tool="change_vendor_bank", approvers=2, reason="new bank details for a vendor"),
    ApprovalRule(tool="pay_invoice", approvers=2, over=10000, reason="a vendor payment of $10,000 or more"),
]


class AuditExport(BaseModel):
    """Push every record entry to the team's own log store, signed (see customs/export.py)."""

    url: str
    format: Literal["customs", "splunk", "datadog"] = "customs"
    batch: int = Field(20, ge=1, le=100)
    max_attempts: int = Field(8, ge=1, le=50)
    include: list[str] = Field(default_factory=list)  # entry kinds to send (clear, deny, policy_change ...); empty: all


class Policy(BaseModel):
    tenant: str = "default"
    version: str = "1"
    # Empty = no agent registry (every agent may use every tool). Non-empty = unregistered agents are denied.
    agents: dict[str, AgentScope] = Field(default_factory=dict)
    sender_domain: str = "example.com"
    allowed_link_domains: list[str] = Field(default_factory=list)
    blocked_link_domains: list[str] = Field(default_factory=list)  # links here are denied, not held for review
    max_cold_touches: int | None = None  # cold emails to one person, within the window, before the sequence ends
    cold_touch_window_days: int = 30
    retention_days: int | None = None  # after this, message text in filed runs is cleared; rulings and the record stay
    suppressed_emails: list[str] = Field(default_factory=list)
    suppressed_domains: list[str] = Field(default_factory=list)
    customer_domains: list[str] = Field(default_factory=list)
    competitor_domains: list[str] = Field(default_factory=list)
    free_email_domains: list[str] = Field(
        default_factory=lambda: ["gmail.com", "yahoo.com", "outlook.com", "hotmail.com", "icloud.com"]
    )
    # Purposes that need recorded consent, and countries where cold outreach needs consent.
    consent_required_purposes: list[str] = Field(default_factory=lambda: ["marketing"])
    consent_required_countries: list[str] = Field(default_factory=list)
    daily_send_cap_per_agent: int = 50
    claim_max_age_days: ClaimAges = Field(default_factory=ClaimAges)
    inspector_timeout_s: float = 9.0  # room for the claim judge (6 s per call, calls run in parallel)
    support: Support = Field(default_factory=Support)
    payables: Payables = Field(default_factory=Payables)
    contracts: dict[str, Contract] = Field(default_factory=lambda: {k: v.model_copy(deep=True) for k, v in DEFAULT_CONTRACTS.items()})
    data_access: dict[str, list[str]] | None = None  # purpose -> fields an agent may read (None: the defaults)
    uncontracted_writes: str = "hold"  # hold | deny | allow: a write_record to a table with no contract
    shadow: list[str] = Field(default_factory=list)  # agent ids (or "*") Customs only watches: it rules, logs what it
    # would have done, and lets the action through. How a team trials Customs on live agents before it enforces.
    auto_rollback: bool = True  # a write the read-back finds wrong or half-done is rolled back, through Customs
    audit_export: AuditExport | None = None  # where to stream the record (the signing secret is never in the rules)
    controller: dict[str, str] | None = None  # for the record of processing: name, contact, dpo, representative
    processing: dict[str, dict] | None = None  # describe a purpose (name, subjects, basis, sources, retention) for the record
    approvals: list[ApprovalRule] = Field(default_factory=lambda: [r.model_copy() for r in DEFAULT_APPROVALS])
    strict_agents: bool = False  # set true to prevent built-in demo agents from being auto-registered
    block_account_collision: bool = True  # hold cold outreach when a colleague at the same domain is already in an active deal
    # Delegation: who may hand which tools to agents (empty: not checked), and tools that need a named person behind them.
    people: dict[str, PersonScope] = Field(default_factory=dict)
    require_actor: list[str] = Field(default_factory=list)  # tools, or "*"
    session: Session = Field(default_factory=Session)
    # An agent the rules don't list: "deny" it, or "watch" it (ruled and logged, let through) so a team sees every
    # agent that's out there before it turns enforcement on.
    new_agents: Literal["deny", "watch"] = "deny"

    def model_post_init(self, __context) -> None:
        if self.strict_agents:
            return
        # Backwards compatibility for legacy demo policies unless strict_agents: true is set.
        if self.agents and "support-agent" not in self.agents:
            self.agents["support-agent"] = SUPPORT_AGENT.model_copy()
        if self.agents and "ap-agent" not in self.agents:
            self.agents["ap-agent"] = AP_AGENT.model_copy()
        if self.agents and "content-agent" not in self.agents:
            self.agents["content-agent"] = CONTENT_AGENT.model_copy()
        if self.agents and "ops-agent" not in self.agents:
            self.agents["ops-agent"] = OPS_AGENT.model_copy()
        if self.agents and "customs-rollback" not in self.agents:
            self.agents["customs-rollback"] = ROLLBACK_AGENT.model_copy()

    @classmethod
    def load(cls, path: str | Path) -> "Policy":
        data = yaml.safe_load(Path(path).read_text()) or {}
        return cls.model_validate(data)
