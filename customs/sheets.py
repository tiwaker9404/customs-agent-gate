"""Google Sheets as a real system of record: in the owner's workspace the warehouse inventory table lives in a
spreadsheet, so a write the agent makes, the read-back that checks it and a rollback that undoes it all hit the
sheet. Free: a Google Cloud service account with the Sheets API on, and the sheet shared with its email.

Set GOOGLE_SERVICE_ACCOUNT_JSON (the key file's JSON, or the same base64-encoded) and GOOGLE_SHEET_ID. The first
use creates an "inventory" tab and fills it from prospects/warehouse.yaml if it's empty.
"""

from __future__ import annotations

import base64
import json
import os
import threading
import time

import httpx

API = "https://sheets.googleapis.com/v4/spreadsheets"
COLUMNS = ["sku", "item", "on_hand", "location", "last_received", "action_id"]


def _b64url(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def service_account() -> dict | None:
    raw = (os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON") or "").strip()
    if not raw:
        return None
    try:
        return json.loads(raw if raw.startswith("{") else base64.b64decode(raw).decode())
    except (ValueError, json.JSONDecodeError):
        return None


class Sheets:
    def __init__(self, client: httpx.Client | None = None) -> None:
        self.sa = service_account()
        self.sheet = (os.getenv("GOOGLE_SHEET_ID") or "").strip()
        self.http = client or httpx.Client(timeout=20)
        self._token: tuple[str, float] | None = None
        self._lock = threading.Lock()
        self._ready = False

    @property
    def enabled(self) -> bool:
        return bool(self.sa and self.sheet)

    # --- auth: a service-account JWT, exchanged for an access token ----------------------------
    def token(self) -> str:
        if self._token and self._token[1] > time.time() + 60:
            return self._token[0]
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding
        now = int(time.time())
        head = _b64url(json.dumps({"alg": "RS256", "typ": "JWT"}).encode())
        claims = _b64url(json.dumps({"iss": self.sa["client_email"], "scope": "https://www.googleapis.com/auth/spreadsheets",
                                     "aud": "https://oauth2.googleapis.com/token", "iat": now, "exp": now + 3600}).encode())
        key = serialization.load_pem_private_key(self.sa["private_key"].encode(), password=None)
        sig = key.sign(f"{head}.{claims}".encode(), padding.PKCS1v15(), hashes.SHA256())
        r = self.http.post("https://oauth2.googleapis.com/token", data={
            "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": f"{head}.{claims}.{_b64url(sig)}"})
        r.raise_for_status()
        self._token = (r.json()["access_token"], now + int(r.json().get("expires_in", 3600)))
        return self._token[0]

    def _call(self, method: str, path: str, **kw) -> dict:
        r = self.http.request(method, f"{API}/{self.sheet}{path}", headers={"Authorization": f"Bearer {self.token()}"}, **kw)
        r.raise_for_status()
        return r.json() if r.content else {}

    # --- the inventory tab ---------------------------------------------------------------------
    def values(self, table: str) -> list[list]:
        self.ensure(table)
        return self._call("GET", f"/values/{table}!A1:F500", params={"valueRenderOption": "UNFORMATTED_VALUE"}).get("values", [])

    def ensure(self, table: str) -> None:
        if self._ready:
            return
        with self._lock:
            if self._ready:
                return
            meta = self._call("GET", "", params={"fields": "sheets.properties.title"})
            if table not in [s["properties"]["title"] for s in meta.get("sheets", [])]:
                self._call("POST", ":batchUpdate", json={"requests": [{"addSheet": {"properties": {"title": table}}}]})
            got = self._call("GET", f"/values/{table}!A1:F2").get("values", [])
            if not got:
                from customs.records import seed
                rows = [COLUMNS] + [[r.get(c, "") for c in COLUMNS] for r in seed(table).values()]
                self._call("PUT", f"/values/{table}!A1", params={"valueInputOption": "RAW"}, json={"values": rows})
            self._ready = True

    @staticmethod
    def _row(cells: list) -> dict:
        r = {c: (cells[i] if i < len(cells) else "") for i, c in enumerate(COLUMNS)}
        out = {k: v for k, v in r.items() if v != "" and k != "action_id"}
        if isinstance(out.get("on_hand"), float) and out["on_hand"].is_integer():
            out["on_hand"] = int(out["on_hand"])
        return out

    def get(self, table: str, key: str) -> tuple[int, dict] | None:
        for i, cells in enumerate(self.values(table)[1:], start=2):
            if cells and str(cells[0]) == key:
                return i, self._row(cells)
        return None

    def put(self, table: str, key: str, row: dict, action_id: str | None) -> None:
        cells = [[row.get(c, "") if c != "action_id" else (action_id or "") for c in COLUMNS]]
        cells[0][0] = key
        found = self.get(table, key)
        if found:
            self._call("PUT", f"/values/{table}!A{found[0]}:F{found[0]}", params={"valueInputOption": "RAW"},
                       json={"values": cells})
        else:
            self._call("POST", f"/values/{table}!A1:append", params={"valueInputOption": "RAW",
                                                                      "insertDataOption": "INSERT_ROWS"}, json={"values": cells})


class SheetRecords:
    """Records, with the inventory table in Google Sheets and everything else where it was."""

    TABLES = ("inventory",)

    def __init__(self, local, sheets: Sheets) -> None:
        self.local, self.sheets = local, sheets

    def get(self, table: str, key: str) -> dict | None:
        if table not in self.TABLES:
            return self.local.get(table, key)
        found = self.sheets.get(table, key)
        return found[1] if found else None

    def rows(self, table: str) -> list[dict]:
        if table not in self.TABLES:
            return self.local.rows(table)
        return [self.sheets._row(c) for c in self.sheets.values(table)[1:] if c]

    def put(self, table: str, key: str, fields: dict, action_id: str | None = None,
            drop: tuple[str, ...] = (), replace: bool = False) -> tuple[dict | None, dict]:
        if table not in self.TABLES:
            return self.local.put(table, key, fields, action_id=action_id, drop=drop, replace=replace)
        before = self.get(table, key)
        after = dict(fields) if replace else {**(before or {}), **{k: v for k, v in fields.items() if k not in drop}}
        self.sheets.put(table, key, after, action_id)
        return before, after
