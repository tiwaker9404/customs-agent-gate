"""Audit export: every entry in a workspace's record, pushed to the team's own log store as it is written.

Set it in the rules, so turning it on or changing where it goes is a versioned, recorded rule change:

    audit_export:
      url: https://siem.example.com/customs     # any https endpoint, Splunk HEC or Datadog's log intake
      format: customs                           # customs | splunk | datadog
      batch: 20                                 # entries per request
      max_attempts: 8                           # then the batch is set aside (listed, replayable) and export moves on

The record itself is the outbox: Customs keeps a cursor (the last entry delivered) and sends what comes after it,
in order, so nothing is skipped across restarts and a receiver can de-duplicate on the event id (workspace:seq).
Delivery is at least once. A failed request is retried with backoff (2, 4, 8 ... seconds, at most 5 minutes).

Every request is signed: `Customs-Signature: t=<unix seconds>,v1=<hex HMAC-SHA256(secret, "<t>.<body>")>`. The secret
is made by Customs, shown once (`POST /v1/audit/export/secret`), and never kept in the rules. A token for Splunk or
Datadog is saved the same way and sent as their auth header. Entries carry no personal data: the record holds
fingerprints and digests, never addresses or message text. Sending happens on a background thread and never slows
or changes a ruling.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import secrets
import threading
import time
import uuid
from datetime import datetime, timezone

import httpx
from sqlalchemy import select

from customs import alerts, db

log = logging.getLogger("customs.export")
MAX_FAILURES = 20


def sign(secret: str, body: bytes, t: int | None = None) -> str:
    t = int(time.time()) if t is None else t
    mac = hmac.new(secret.encode(), f"{t}.".encode() + body, hashlib.sha256).hexdigest()
    return f"t={t},v1={mac}"


def verify(secret: str, body: bytes, header: str, tolerance_s: int = 300, now: int | None = None) -> bool:
    """What a receiver runs: the signature matches and is recent (so a captured request can't be replayed later)."""
    try:
        parts = dict(p.split("=", 1) for p in header.split(","))
        t = int(parts["t"])
    except (ValueError, KeyError):
        return False
    now = int(time.time()) if now is None else now
    if abs(now - t) > tolerance_s:
        return False
    return hmac.compare_digest(sign(secret, body, t), header)


def check_url(url: str) -> None:
    """https only, and no private or internal addresses unless this is a self-hosted install that allows them."""
    if os.getenv("CUSTOMS_EXPORT_ALLOW_PRIVATE") == "1":
        from urllib.parse import urlparse
        u = urlparse(url)
        if u.scheme not in ("https", "http") or not u.hostname:
            raise alerts.BadWebhook("the export address must be an http(s) URL")
        return
    alerts.check_webhook(url)


def _event(ws: str, e: dict) -> dict:
    from customs.privacy import _fingerprint_emails
    rec = _fingerprint_emails(e["record"])  # entries written before args were fingerprinted, too
    at = (rec.get("verdict") or {}).get("decided_at") or rec.get("at")
    return {"id": f"{ws}:{e['seq']}", "workspace": ws, "seq": e["seq"], "action_id": e["action_id"],
            "decision": e["decision"], "at": at, "hash": e["hash"], "prev_hash": e["prev_hash"], "record": rec}


def _epoch(at) -> float:
    try:
        return datetime.fromisoformat(str(at)).timestamp()
    except (TypeError, ValueError):
        return time.time()


def render(fmt: str, ws: str, events: list[dict], auth: str | None) -> tuple[bytes, dict]:
    """The request body and headers for one batch, in the receiver's own format."""
    headers = {"Content-Type": "application/json", "User-Agent": "Customs-Audit-Export/1"}
    if fmt == "splunk":  # HTTP Event Collector: one JSON object per event, concatenated
        body = "\n".join(json.dumps({"time": _epoch(ev["at"]), "source": "customs", "sourcetype": "customs:audit",
                                     "host": ws, "event": ev}, sort_keys=True) for ev in events)
        if auth:
            headers["Authorization"] = f"Splunk {auth}"
    elif fmt == "datadog":  # Logs intake v2: an array of log items
        body = json.dumps([{"ddsource": "customs", "service": "customs", "hostname": ws,
                            "ddtags": f"workspace:{ws},decision:{ev['decision']}", "message": json.dumps(ev, sort_keys=True)}
                           for ev in events])
        if auth:
            headers["DD-API-KEY"] = auth
    else:
        body = json.dumps({"workspace": ws, "events": events}, sort_keys=True)
        if auth:
            headers["Authorization"] = f"Bearer {auth}"
    return body.encode(), headers


class Exporter:
    """One background sender per process. `kick(ws)` after an append; `deliver(ws)` sends what's due, now."""

    def __init__(self, spaces, http: httpx.Client | None = None, autostart: bool = True) -> None:
        self.spaces = spaces
        self.http = http or httpx.Client(timeout=10, follow_redirects=False)
        self._wake = threading.Event()
        self._due: dict[str, float] = {}  # workspace -> when to try next
        self._lock = threading.Lock()
        self._ws_locks: dict[str, threading.Lock] = {}
        self._thread = None
        self.autostart = autostart

    # --- state, kept in the workspace's settings row (out of the rules) ---------------------------------------
    def state(self, ws: str) -> dict:
        s = alerts.get(self.spaces.engine, ws)
        return {"cursor": int(s.get("export_cursor") or 0), "attempts": int(s.get("export_attempts") or 0),
                "failures": s.get("export_failures") or [], "last_error": s.get("export_last_error"),
                "last_delivered_at": s.get("export_last_delivered_at"), "has_secret": bool(s.get("export_secret")),
                "has_auth": bool(s.get("export_auth"))}

    def _save(self, ws: str, **kv) -> None:
        alerts.put(self.spaces.engine, ws, {f"export_{k}": v for k, v in kv.items()})

    def rotate_secret(self, ws: str, auth: str | None = None) -> str:
        secret = "whsec_" + secrets.token_hex(24)
        vals = {"secret": secret}
        if auth is not None:
            vals["auth"] = auth or None
        self._save(ws, **vals)
        return secret

    def _secrets(self, ws: str) -> tuple[str, str | None]:
        s = alerts.get(self.spaces.engine, ws)
        secret = s.get("export_secret")
        if not secret:  # turned on in the rules before anyone asked for a secret: make one (shown on request)
            secret = self.rotate_secret(ws)
        return secret, s.get("export_auth")

    # --- sending ---------------------------------------------------------------------------------------------
    def kick(self, ws: str) -> None:
        with self._lock:
            self._due.setdefault(ws, 0.0)
        if self.autostart and (self._thread is None or not self._thread.is_alive()):
            self._thread = threading.Thread(target=self._run, name="customs-export", daemon=True)
            self._thread.start()
        self._wake.set()

    def _run(self) -> None:
        while True:
            self._wake.wait(timeout=5)
            self._wake.clear()
            now = time.time()
            with self._lock:
                ready = [ws for ws, t in self._due.items() if t <= now]
            for ws in ready:
                try:
                    more = self.deliver(ws)
                except Exception as exc:  # never let one workspace stop the others
                    log.warning("audit export for %s failed: %s", ws, exc)
                    more = None
                with self._lock:
                    if more is None:
                        self._due.pop(ws, None)
                    else:
                        self._due[ws] = more
                if more is not None and more <= time.time():
                    self._wake.set()

    def deliver(self, ws: str) -> float | None:
        """Send the next batch. Returns when to call again (now, or after a backoff), or None when caught up."""
        lock = self._ws_locks.setdefault(ws, threading.Lock())
        with lock:
            w = self.spaces.get(ws)
            cfg = w.gate.policy.audit_export
            if cfg is None:
                return None
            st = self.state(ws)
            entries = w.gate.audit.entries_after(st["cursor"], limit=max(1, min(100, cfg.batch)))
            if not entries:
                return None
            keep = [e for e in entries if not cfg.include or e["decision"] in cfg.include]
            last = entries[-1]["seq"]
            if not keep:  # nothing in this stretch is wanted: move past it
                self._save(ws, cursor=last)
                return time.time()
            events = [_event(ws, e) for e in keep]
            secret, auth = self._secrets(ws)
            body, headers = render(cfg.format, ws, events, auth)
            headers.update({"Customs-Signature": sign(secret, body), "Customs-Delivery": uuid.uuid4().hex,
                            "Customs-Events": f"{events[0]['id']}..{events[-1]['id']}"})
            error = None
            try:
                check_url(cfg.url)
                r = self.http.post(cfg.url, content=body, headers=headers)
                if not 200 <= r.status_code < 300:
                    error = f"HTTP {r.status_code}: {r.text[:160]}"
            except alerts.BadWebhook as exc:
                error = f"refused: {exc}"
            except httpx.HTTPError as exc:
                error = f"{type(exc).__name__}: {str(exc)[:160]}"
            now = datetime.now(timezone.utc).isoformat(timespec="seconds")
            if error is None:
                self._save(ws, cursor=last, attempts=0, last_error=None, last_delivered_at=now)
                return time.time()
            attempts = st["attempts"] + 1
            if attempts >= cfg.max_attempts:  # set the batch aside so one bad entry can't stop the rest
                failures = (st["failures"] + [{"from_seq": entries[0]["seq"], "to_seq": last, "error": error,
                                                "at": now}])[-MAX_FAILURES:]
                self._save(ws, cursor=last, attempts=0, failures=failures, last_error=error)
                return time.time()
            self._save(ws, attempts=attempts, last_error=error)
            return time.time() + min(300, 2 ** attempts)

    def replay(self, ws: str, from_seq: int) -> None:
        """Send again from an entry on (after the receiver was down past the retries, or to backfill a new one)."""
        self._save(ws, cursor=max(0, from_seq - 1), attempts=0, failures=None)
        self.kick(ws)

    def status(self, ws: str) -> dict:
        w = self.spaces.get(ws)
        cfg = w.gate.policy.audit_export
        st = self.state(ws)
        with self.spaces.engine.connect() as c:
            a = db.audit
            top = c.execute(select(a.c.seq).where(a.c.tenant == ws).order_by(a.c.seq.desc()).limit(1)).scalar() or 0
        return {"configured": cfg is not None, "url": alerts.masked(cfg.url) if cfg else None,
                "format": cfg.format if cfg else None, "delivered_through": st["cursor"], "latest_entry": top,
                "behind": max(0, top - st["cursor"]) if cfg else 0, "retrying": st["attempts"],
                "last_error": st["last_error"], "last_delivered_at": st["last_delivered_at"],
                "set_aside": st["failures"], "has_secret": st["has_secret"], "has_auth": st["has_auth"]}
