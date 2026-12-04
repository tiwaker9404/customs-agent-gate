"""Tell a person when something needs them: an action held for review, a read-back that failed, an action an
agent reported that never cleared.

Each workspace can save one webhook: a Slack incoming webhook, or any https endpoint that takes the same JSON.
It's kept out of the rules (rules show up in diffs and history; a webhook URL works like a password). Sending
happens on a background thread and never slows or changes a ruling.
"""
from __future__ import annotations

import json
import logging
import os
import threading
from urllib.parse import urlparse

import httpx
from sqlalchemy import delete, insert, select

from customs.db import settings

log = logging.getLogger("customs.alerts")

PUBLIC_URL = os.getenv("CUSTOMS_PUBLIC_URL", "https://customs-api-wuy4.onrender.com").rstrip("/")


class BadWebhook(ValueError):
    pass


def check_webhook(url: str) -> None:
    from customs.sources import UnsafeURL, check_public_url
    u = urlparse(url)
    if u.scheme != "https" or not u.hostname:
        raise BadWebhook("the webhook must be an https address")
    try:
        check_public_url(url)
    except UnsafeURL as exc:
        raise BadWebhook(str(exc)) from None


def get(engine, ws: str) -> dict:
    with engine.connect() as c:
        row = c.execute(select(settings.c.json).where(settings.c.tenant == ws)).first()
    return json.loads(row[0]) if row else {}


def put(engine, ws: str, values: dict) -> dict:
    cur = {**get(engine, ws), **values}
    cur = {k: v for k, v in cur.items() if v not in (None, "")}
    with engine.begin() as c:
        c.execute(delete(settings).where(settings.c.tenant == ws))
        c.execute(insert(settings).values(tenant=ws, json=json.dumps(cur)))
    return cur


def masked(url: str | None) -> str | None:
    """Show which webhook is saved without showing the secret part."""
    if not url:
        return None
    u = urlparse(url)
    tail = u.path.rstrip("/").rsplit("/", 1)[-1]
    return f"{u.scheme}://{u.hostname}/…{tail[-4:]}" if tail else f"{u.scheme}://{u.hostname}/…"


def message(kind: str, ws: str, *, who: str | None, reasons: list[str], detail: str | None = None) -> dict:
    link = f"{PUBLIC_URL}/?ws={ws}"
    head = {
        "hold": f"Customs held an action{f' for {who}' if who else ''}. It's waiting for you.",
        "readback": "A read-back failed: something that cleared didn't happen as filed.",
        "uncleared": "An agent reported an action that never cleared Customs.",
        "test": "Test from Customs: alerts for this workspace reach this channel.",
    }[kind]
    lines = [head, *[f"• {r}" for r in reasons[:4]]]
    if detail:
        lines.append(detail)
    lines.append(f"Review it: {link}" if kind != "test" else f"Workspace: {link}")
    text = "\n".join(lines)
    return {"text": text}


def send(url: str, payload: dict, client: httpx.Client | None = None) -> tuple[bool, str]:
    try:
        from customs.http import using
        with using(client, timeout=8) as h:
            r = h.post(url, json=payload)
        return (r.status_code < 300, f"HTTP {r.status_code}")
    except httpx.HTTPError as exc:
        return (False, type(exc).__name__)


def notify(engine, ws: str, kind: str, **kw) -> None:
    """Fire and forget: look up the workspace's webhook and post on a background thread."""
    try:
        url = get(engine, ws).get("webhook")
    except Exception:  # alerts must never break a ruling
        return
    if not url:
        return

    def go() -> None:
        ok, why = send(url, message(kind, ws, **kw))
        if not ok:
            log.warning("alert to %s failed: %s", masked(url), why)

    threading.Thread(target=go, daemon=True).start()
