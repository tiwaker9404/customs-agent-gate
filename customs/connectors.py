"""Real-world connectors, used only by the owner's workspace: HubSpot and Salesforce CRM writes."""

from __future__ import annotations

import os

import httpx

TOKEN_VARS = ("HUBSPOT_ACCESS_TOKEN", "HUBSPOT_PRIVATE_APP_TOKEN", "HUBSPOT_API_KEY", "HUBSPOT_TOKEN", "HUBSPOT_API")


def hubspot_token() -> str | None:
    return next((os.environ[v] for v in TOKEN_VARS if os.getenv(v)), None)


class HubSpot:
    def __init__(self, client: httpx.Client | None = None) -> None:
        self.token = hubspot_token()
        self.http = client or httpx.Client(timeout=15)

    @property
    def enabled(self) -> bool:
        return bool(self.token)

    def upsert_contact(self, email: str, company: str | None, website: str | None, note: str | None = None) -> dict:
        if not self.enabled:
            return {"written": False, "why": "HubSpot not configured"}
        props = {k: v for k, v in {"email": email, "company": company, "website": website}.items() if v}
        r = self.http.post(
            "https://api.hubapi.com/crm/v3/objects/contacts/batch/upsert",
            headers={"Authorization": f"Bearer {self.token}"},
            json={"inputs": [{"idProperty": "email", "id": email, "properties": props}]},
        )
        ok = r.status_code < 300
        out = {"written": ok, "status": r.status_code, "system": "hubspot"}  # noqa: one write, read back after
        if ok:
            results = r.json().get("results", [])
            out["hubspot_id"] = results[0].get("id") if results else None
        else:
            try:
                out["error"] = r.json().get("message", "")[:300]
            except Exception:
                out["error"] = r.text[:300]
        return out

    def delete_contact(self, email: str) -> dict:
        """Erasure: archive the contact in HubSpot (looked up by email)."""
        r = self.http.delete(f"https://api.hubapi.com/crm/v3/objects/contacts/{email}",
                             params={"idProperty": "email"}, headers={"Authorization": f"Bearer {self.token}"})
        return {"deleted": r.status_code in (200, 204), "status": r.status_code,
                **({"why": "no such contact"} if r.status_code == 404 else {})}

    def get_contact(self, email: str) -> dict | None:
        """Read a contact back by email, to confirm a write actually landed."""
        if not self.enabled:
            return None
        r = self.http.get(f"https://api.hubapi.com/crm/v3/objects/contacts/{email}",
                          params={"idProperty": "email", "properties": "email,company,website"},
                          headers={"Authorization": f"Bearer {self.token}"})
        if r.status_code == 404:
            return {}
        r.raise_for_status()
        return r.json().get("properties", {})


SF_API = "v62.0"


def _soql_str(s: str) -> str:
    return "'" + s.replace("\\", "\\\\").replace("'", "\\'") + "'"


class Salesforce:
    """Salesforce leads, through a connected app's client-credentials flow (works with a free Developer
    Edition org). Set SALESFORCE_INSTANCE_URL (https://<your-domain>.my.salesforce.com),
    SALESFORCE_CLIENT_ID and SALESFORCE_CLIENT_SECRET."""

    def __init__(self, client: httpx.Client | None = None) -> None:
        self.instance = (os.getenv("SALESFORCE_INSTANCE_URL") or "").rstrip("/")
        self.client_id, self.secret = os.getenv("SALESFORCE_CLIENT_ID"), os.getenv("SALESFORCE_CLIENT_SECRET")
        self.http = client or httpx.Client(timeout=15)
        self._token: str | None = None

    @property
    def enabled(self) -> bool:
        return bool(self.instance and self.client_id and self.secret)

    def _auth(self) -> str:
        r = self.http.post(f"{self.instance}/services/oauth2/token", data={
            "grant_type": "client_credentials", "client_id": self.client_id, "client_secret": self.secret})
        r.raise_for_status()
        body = r.json()
        self.instance = body.get("instance_url", self.instance).rstrip("/")
        self._token = body["access_token"]
        return self._token

    def _call(self, method: str, path: str, **kw) -> httpx.Response:
        token = self._token or self._auth()
        r = self.http.request(method, f"{self.instance}/services/data/{SF_API}{path}",
                              headers={"Authorization": f"Bearer {token}"}, **kw)
        if r.status_code == 401:  # the token expired: get a new one, once
            r = self.http.request(method, f"{self.instance}/services/data/{SF_API}{path}",
                                  headers={"Authorization": f"Bearer {self._auth()}"}, **kw)
        return r

    def _find(self, email: str) -> dict | None:
        r = self._call("GET", "/query", params={
            "q": f"SELECT Id, Email, Company, Website, Status FROM Lead WHERE Email = {_soql_str(email)} LIMIT 1"})
        r.raise_for_status()
        recs = r.json().get("records", [])
        return recs[0] if recs else None

    def upsert_contact(self, email: str, company: str | None, website: str | None, note: str | None = None,
                       name: str | None = None) -> dict:
        if not self.enabled:
            return {"written": False, "why": "Salesforce not configured", "system": "salesforce"}
        parts = (name or email.split("@")[0]).split()
        fields = {"Email": email, "LastName": parts[-1][:80], "FirstName": " ".join(parts[:-1])[:40] or None,
                  "Company": company or (email.split("@")[-1] if "@" in email else "Unknown"), "Website": website}
        if note:
            fields["Description"] = note[:1000]
        fields = {k: v for k, v in fields.items() if v}
        try:
            found = self._find(email)
            if found:
                fields.pop("LastName", None); fields.pop("FirstName", None)  # don't rename a person someone already has
                r = self._call("PATCH", f"/sobjects/Lead/{found['Id']}", json=fields)
                lead_id = found["Id"]
            else:
                r = self._call("POST", "/sobjects/Lead", json=fields)
                lead_id = r.json().get("id") if r.status_code < 300 else None
        except httpx.HTTPError as exc:
            return {"written": False, "system": "salesforce", "error": type(exc).__name__}
        ok = r.status_code < 300
        out = {"written": ok, "status": r.status_code, "system": "salesforce", "salesforce_id": lead_id}
        if not ok:
            try:
                err = r.json()
                out["error"] = (err[0].get("message") if isinstance(err, list) else str(err))[:300]
            except Exception:
                out["error"] = r.text[:300]
        return out

    def delete_contact(self, email: str) -> dict:
        """Erasure: delete the lead in Salesforce."""
        rec = self._find(email)
        if not rec:
            return {"deleted": False, "why": "no such lead"}
        r = self._call("DELETE", f"/sobjects/Lead/{rec['Id']}")
        return {"deleted": r.status_code < 300, "status": r.status_code}

    def get_contact(self, email: str) -> dict | None:
        """Read the lead back by email, to confirm a write actually landed."""
        if not self.enabled:
            return None
        rec = self._find(email)
        return {"email": rec.get("Email"), "company": rec.get("Company"), "website": rec.get("Website"),
                "status": rec.get("Status")} if rec else {}
