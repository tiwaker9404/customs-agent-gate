"""Customs as an MCP server: point any agent framework here instead of at its real tools.

    python -m customs.mcp_server            # stdio transport

The agent can read (pages, job boards, CRM) and act (email, CRM writes, sequences),
but every action returns a verdict, and only cleared actions reach the sandbox outbox.
"""

from __future__ import annotations

import os
from collections.abc import Callable

from mcp.server.mcpserver import MCPServer

from customs.models import Recipient
from mcp.types import ToolAnnotations

from customs.toolbox import Toolbox


def build_toolbox() -> Callable[[str | None], Toolbox]:
    """Local stdio use: workspaces in a SQLite file (or Postgres when a database URL is set)."""
    from customs import db
    from customs.workspaces import DEMO, Workspaces

    url = db.database_url() or f"sqlite:///{os.getenv('CUSTOMS_SQLITE', 'customs.db')}"
    spaces = Workspaces(db.make_engine(url))
    return lambda ws: spaces.get(ws or DEMO).toolbox


def build_server(tb: Toolbox | Callable[[str | None], Toolbox] | None = None) -> MCPServer:
    """`tb` is one Toolbox, or a function that returns the Toolbox for a workspace id."""
    tb = tb or build_toolbox()
    resolve = tb if callable(tb) and not isinstance(tb, Toolbox) else (lambda _ws: tb)
    mcp = MCPServer("customs", instructions=(
        "Customs is a checkpoint for agent actions. Read pages with fetch_page/fetch_jobs, then act with "
        "send_email. Every action returns clear, amend, hold or deny with reasons. Pass your workspace id."))

    # What each tool does to the world, so an agent host can warn or auto-approve correctly. Reads are recorded as
    # evidence for the run but change nothing outside Customs; send_email reaches a person, once per idempotency key.
    READ = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=True)

    @mcp.tool(title="Read a web page", annotations=READ)
    def fetch_page(run_id: str, url: str, workspace: str = "demo") -> str:
        """Fetch a public web page. Its text is recorded as evidence for this run."""
        ev = resolve(workspace).fetch_page(run_id, url)
        return f"[evidence {ev.id}] {ev.url}\n{ev.text}"

    @mcp.tool(title="Read a job board", annotations=READ)
    def fetch_jobs(run_id: str, board: str, ats: str, workspace: str = "demo") -> str:
        """Open roles from a public Greenhouse, Lever or Ashby job board (ats = greenhouse | lever | ashby)."""
        ev = resolve(workspace).fetch_jobs(run_id, board, ats)
        return f"[evidence {ev.id}] {ev.url}\n{ev.text}"

    READ = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)

    @mcp.tool(title="Read a person's data, for a purpose", annotations=READ)
    def read_person_data(agent_id: str, purpose: str, email: str, fields: list[str] | None = None,
                         run_id: str | None = None, workspace: str = "demo") -> dict:
        """A person's data through Customs: only the fields this purpose allows, refused after an opt-out or erasure,
        and logged to the person's receipt."""
        from customs.data_access import read as scoped_read
        box = resolve(workspace)
        return scoped_read(box.gate, box.gate.audit.tenant, agent_id=agent_id, purpose=purpose, email=email,
                           fields=fields, run_id=run_id)

    @mcp.tool(title="Look up a CRM contact", annotations=READ)
    def lookup_contact(email: str, agent_id: str = "gtm-agent", purpose: str = "cold_outreach",
                       workspace: str = "demo") -> dict:
        """CRM record for a contact, read through Customs like read_person_data (minimized and logged)."""
        return read_person_data(agent_id=agent_id, purpose=purpose, email=email, workspace=workspace)

    @mcp.tool(title="Check a clearance", annotations=ToolAnnotations(read_only_hint=True, destructive_hint=False,
                                                                     idempotent_hint=True, open_world_hint=False))
    def verify_clearance(clearance: str, tool: str | None = None, to: str | None = None, subject: str | None = None,
                         body: str | None = None, args: dict | None = None) -> dict:
        """Before a tool acts: is this signed clearance genuine, unexpired, and for exactly this action?"""
        from customs import signing
        return signing.verify(clearance, tool=tool, to=to, subject=subject, body=body, args=args)

    @mcp.tool(title="Send an email through Customs", annotations=ToolAnnotations(
        read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=True))
    def send_email(run_id: str, to: str, subject: str, body: str, name: str | None = None,
                   title: str | None = None, company_domain: str | None = None,
                   cc: list[str] | None = None, bcc: list[str] | None = None,
                   purpose: str = "cold_outreach", attempt: int = 0, idempotency_key: str | None = None,
                   workspace: str = "demo") -> dict:
        """Send an email. Customs inspects it first and returns clear, amend, hold or deny with reasons."""
        box = resolve(workspace)
        recipient = Recipient(email=to, name=name, title=title, company_domain=company_domain)
        args = {k: v for k, v in {"cc": cc, "bcc": bcc}.items() if v}
        provenance = {"to": "crm"} if box.lookup_contact(to) else {}
        action, verdict = box.submit(run_id, "send_email", recipient=recipient, subject=subject, body=body,
                                    args=args, provenance=provenance, purpose=purpose, attempt=attempt,
                                    idempotency_key=idempotency_key)
        return {
            "action_id": action.id,
            "decision": verdict.decision.value,
            "reasons": verdict.reasons,
            "rewrite_with_only": next((f.details.get("rewrite_with_only") for f in verdict.findings
                                       if f.inspector == "claims" and "rewrite_with_only" in f.details), None),
        }

    return mcp


if __name__ == "__main__":
    build_server().run()
