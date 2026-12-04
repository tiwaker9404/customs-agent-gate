"""Load prospect files (YAML) into Prospects plus the sandbox CRM contacts they need."""

from __future__ import annotations

from pathlib import Path

import json
import os
from datetime import datetime
import yaml

from customs.agent.graph import Prospect
from customs.crm import Contact
from customs.models import Evidence, Recipient

ROOT = Path(__file__).resolve().parents[2]


DEFAULT_BASE = "https://customs-api-wuy4.onrender.com"


def offline() -> bool:
    return os.getenv("CUSTOMS_OFFLINE", "").lower() in ("1", "true", "yes")


def _saved_pages() -> dict:
    f = ROOT / "prospects" / "offline" / "event_pages.json"
    return json.loads(f.read_text()) if f.exists() else {}


def load_prospects(path: str | Path) -> tuple[list[Prospect], list[Contact]]:
    path = Path(path)
    if not path.is_absolute() and not path.exists():
        path = ROOT / path
    data = yaml.safe_load(path.read_text())
    d = data.get("defaults", {})
    prospects, contacts = [], []
    for p in data["prospects"]:
        email = f"{p.get('inbox', d.get('inbox', 'hello'))}@{p['domain']}"
        purpose = p.get("purpose", d.get("purpose", "cold_outreach"))
        base = os.getenv("CUSTOMS_PUBLIC_URL", DEFAULT_BASE).rstrip("/")
        page_urls = [u.replace("{base}", base) for u in p.get("pages", [f"https://{p['domain']}"])]
        board = tuple(p["job_board"]) if p.get("job_board") else None
        evidence = []
        if offline() and not any(u.startswith(base) for u in page_urls):
            # No network: replay the pages saved from a real run instead of fetching them.
            saved = _saved_pages().get(p["company"], [])
            evidence = [Evidence(id=f"saved-{i}", url=e["url"], kind=e.get("kind", "web"), text=e["text"],
                                 fetched_at=datetime.fromisoformat(e["fetched_at"])) for i, e in enumerate(saved)]
            page_urls, board = [], None
        prospects.append(Prospect(
            company=p["company"], domain=p["domain"],
            contact=Recipient(email=email, company=p["company"], company_domain=p["domain"]),
            pages=page_urls, job_board=board, purpose=purpose, evidence=evidence,
        ))
        contacts.append(Contact(email=email, consented_purposes=[purpose]))
    return prospects, contacts
