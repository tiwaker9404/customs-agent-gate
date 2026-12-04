"""Customs client: one decorator puts a checkpoint in front of any tool that changes the world.

    from customs_client import Customs, Amend

    customs = Customs(api_key="cus_...", agent_id="gtm-agent")

    @customs.guard("send_email")
    def send_email(to: str, subject: str, body: str) -> str:
        return my_mailer.send(to, subject, body)

    with customs.run() as run:
        run.saw("https://ketch.com", page_text)          # what the agent read, so claims can be checked
        try:
            send_email(to="hello@ketch.com", subject=s, body=b)
        except Amend as e:
            b = rewrite(b, keep_only=e.supported_claims)  # one rewrite, then send again
            send_email(to="hello@ketch.com", subject=s, body=b)

Before the tool runs, the call goes to Customs. If it clears, the tool runs and Customs is told it ran, so it can
check that what ran is what cleared, and that it ran once. If it doesn't clear, the tool never runs and you get
an exception that says why. If Customs can't be reached, the tool doesn't run either (fail closed).
"""
from __future__ import annotations

import contextvars
import functools
import os
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Callable, Iterator

import httpx

__all__ = ["Customs", "Run", "Ruling", "NotCleared", "Amend", "Held", "Denied", "Unavailable"]
__version__ = "0.1.0"

DEFAULT_URL = "https://customs-api-wuy4.onrender.com"


class Ruling(dict):
    """The verdict Customs returned: decision, findings, policy version, latency."""

    @property
    def decision(self) -> str:
        return self["decision"]

    @property
    def already_ran(self) -> bool:
        """A retry of an action that already happened (same run and step): don't run the tool again."""
        return bool(self.get("already_ran"))

    @property
    def reasons(self) -> list[str]:
        return [f["reason"] for f in self.get("findings", []) if f.get("decision") != "clear"]

    @property
    def supported_claims(self) -> list[str]:
        for f in self.get("findings", []):
            if f.get("inspector") == "claims":
                return f.get("details", {}).get("rewrite_with_only", [])
        return []


class NotCleared(Exception):
    def __init__(self, ruling: Ruling) -> None:
        self.ruling = ruling
        super().__init__(f"{ruling.decision}: " + "; ".join(ruling.reasons))

    @property
    def reasons(self) -> list[str]:
        return self.ruling.reasons

    @property
    def supported_claims(self) -> list[str]:
        return self.ruling.supported_claims


class Amend(NotCleared):
    """Fixable: rewrite (for example, drop the claims no source supports) and call again once."""


class Held(NotCleared):
    """Waiting for a person in the Customs review queue. Nothing was done."""


class Denied(NotCleared):
    """Blocked. Nothing was done, and the attempt is on the record."""


class Unavailable(Exception):
    """Customs couldn't be reached, so the action was not taken."""


_RUN: contextvars.ContextVar["Run | None"] = contextvars.ContextVar("customs_run", default=None)


class Run:
    """One agent task: what it read, where its values came from, and how many tries it has had."""

    def __init__(self, run_id: str | None = None) -> None:
        self.id = run_id or uuid.uuid4().hex[:12]
        self.evidence: list[dict] = []
        self.provenance: dict[str, str] = {}
        self.attempts: dict[str, int] = {}

    def saw(self, url: str, text: str, kind: str = "web", fetched_at: datetime | None = None) -> str:
        """Record something the agent read. Claims in its emails are checked against these."""
        eid = f"e{len(self.evidence) + 1}"
        self.evidence.append({"id": eid, "url": url, "kind": kind, "text": text,
                              "fetched_at": (fetched_at or datetime.now(timezone.utc)).isoformat()})
        return eid

    def trust(self, field: str, source: str) -> None:
        """Say where a value came from: "crm", "user", "policy", or "web:<evidence id>"."""
        self.provenance[field] = source


def _default_action(kwargs: dict) -> dict:
    """send_email(to=..., subject=..., body=...) style calls. Everything else goes in args."""
    rest = {k: v for k, v in kwargs.items() if k not in ("to", "recipient", "subject", "body")}
    to = kwargs.get("to") or kwargs.get("recipient")
    recipient = to if isinstance(to, dict) else ({"email": to} if to else None)
    if recipient and "@" in recipient.get("email", "") and "company_domain" not in recipient:
        recipient = {**recipient, "company_domain": recipient["email"].split("@", 1)[1]}
    return {"recipient": recipient, "subject": kwargs.get("subject"), "body": kwargs.get("body"), "args": rest}


class Customs:
    def __init__(self, api_key: str | None = None, base_url: str | None = None, agent_id: str = "agent",
                 purpose: str = "cold_outreach", workspace: str | None = None, timeout: float = 15.0,
                 client: httpx.Client | None = None, actor: str | None = None,
                 delegation: list[str] | None = None) -> None:
        self.api_key = api_key or os.getenv("CUSTOMS_API_KEY")
        self.base_url = (base_url or os.getenv("CUSTOMS_URL") or DEFAULT_URL).rstrip("/")
        self.agent_id, self.purpose, self.workspace = agent_id, purpose, workspace
        # on whose behalf: the person (an SSO subject or email) and the hands it passed through, ending with this agent
        self.actor, self.delegation = actor, delegation or ([actor, agent_id] if actor else [])
        self.http = client or httpx.Client(timeout=timeout)

    # --- plumbing ---------------------------------------------------------------------
    def _headers(self) -> dict:
        h = {"content-type": "application/json"}
        if self.api_key:
            h["authorization"] = f"Bearer {self.api_key}"
        elif self.workspace:
            h["x-workspace"] = self.workspace
        return h

    def _post(self, path: str, payload: dict) -> httpx.Response:
        url = path if self.base_url == "" else f"{self.base_url}{path}"
        try:
            return self.http.post(url, json=payload, headers=self._headers())
        except httpx.HTTPError as exc:
            raise Unavailable(f"couldn't reach Customs at {self.base_url}: {type(exc).__name__}") from exc

    @contextmanager
    def run(self, run_id: str | None = None) -> Iterator[Run]:
        r = Run(run_id)
        token = _RUN.set(r)
        try:
            yield r
        finally:
            _RUN.reset(token)

    # --- the checkpoint -----------------------------------------------------------------
    def inspect(self, tool: str, *, recipient: dict | None = None, subject: str | None = None,
                body: str | None = None, args: dict | None = None, purpose: str | None = None,
                provenance: dict | None = None) -> tuple[str, Ruling]:
        run = _RUN.get() or Run()
        key = f"{tool}:{(recipient or {}).get('email', '')}"
        action_id = uuid.uuid4().hex[:12]
        payload = {"id": action_id, "tool": tool, "agent_id": self.agent_id, "purpose": purpose or self.purpose,
                   "recipient": recipient, "subject": subject, "body": body, "args": args or {},
                   "provenance": {"to": "user", **run.provenance, **(provenance or {})},
                   "evidence": run.evidence, "attempt": run.attempts.get(key, 0), "run_id": run.id,
                   "idempotency_key": f"{run.id}:{key}:{run.attempts.get(key, 0)}",
                   **({"actor": self.actor, "delegation": self.delegation} if self.actor else {})}
        r = self._post("/v1/inspect", payload)
        if r.status_code >= 400:
            raise Unavailable(f"Customs answered {r.status_code}: {r.text[:200]}")
        ruling = Ruling(r.json())
        if ruling.decision == "amend":
            run.attempts[key] = run.attempts.get(key, 0) + 1
        return ruling.get("action_id") or action_id, ruling  # a retry answers with the original action's id

    def done(self, action_id: str, *, ok: bool = True, recipient_email: str | None = None,
             subject: str | None = None, body: str | None = None, result: Any = None) -> dict:
        """Tell Customs the action ran. Returns its checks (what ran is what cleared; it ran once)."""
        r = self._post(f"/v1/actions/{action_id}/done", {
            "ok": ok, "executed": {"recipient_email": recipient_email, "subject": subject, "body": body},
            "result": result if isinstance(result, dict) else ({"value": str(result)[:500]} if result is not None else {})})
        return r.json() if r.status_code < 500 else {"ok": False, "error": r.text[:200]}

    def guard(self, tool: str, *, purpose: str | None = None,
              to_action: Callable[[dict], dict] | None = None) -> Callable:
        """Decorate a tool function. Call it with keyword arguments.

        to_action maps the call's kwargs to {"recipient", "subject", "body", "args"}; the default reads
        to/subject/body and puts everything else in args.
        """
        def wrap(fn: Callable) -> Callable:
            @functools.wraps(fn)
            def guarded(*args: Any, **kwargs: Any) -> Any:
                if args:
                    raise TypeError(f"call {fn.__name__} with keyword arguments so Customs can read them")
                parts = (to_action or _default_action)(kwargs)
                action_id, ruling = self.inspect(tool, purpose=purpose, **parts)
                if ruling.decision != "clear":
                    raise {"amend": Amend, "hold": Held, "deny": Denied}.get(ruling.decision, Denied)(ruling)
                if ruling.already_ran:  # the agent crashed after this ran and is replaying: skip it
                    guarded.last_checks = {"ok": True, "already_ran": True, "action_id": action_id}
                    return None
                email = (parts.get("recipient") or {}).get("email")
                try:
                    result = fn(**kwargs)
                except Exception:
                    self.done(action_id, ok=False, recipient_email=email, subject=parts.get("subject"),
                              body=parts.get("body"))
                    raise
                guarded.last_checks = self.done(action_id, ok=True, recipient_email=email,
                                                subject=parts.get("subject"), body=parts.get("body"), result=result)
                return result
            guarded.last_checks = None
            return guarded
        return wrap
