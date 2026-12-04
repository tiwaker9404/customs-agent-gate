"""Smoke test every feature against a running Customs, the way a visitor would use it. Run it the morning of a demo.

    python scripts/smoke_live.py https://customs-api-wuy4.onrender.com

Opens a fresh workspace and runs every agent with no fault and with each fault on its own, every reply, a held
action decided both ways, a rollback, the vendor callback, privacy requests start to finish, an erasure, rule
changes (preview, save, restore), watch-only mode, keys, the audit export, and every read page; then checks the
shared demo, the eight-week sample and each judge's workspace. Prints one line per check and exits non-zero if any
failed. Uses no secrets and touches only the new workspace (plus reads elsewhere).
"""
from __future__ import annotations

import json
import sys
import time

import httpx

B = (sys.argv[1] if len(sys.argv) > 1 else "https://customs-api-wuy4.onrender.com").rstrip("/")
_http = httpx.Client(timeout=120, follow_redirects=True)


class _Retrying:
    """One retry on a dropped connection; a second drop is a failed check, not a crash of the whole run."""

    def __getattr__(self, method):
        def call(*a, **kw):
            for attempt in (1, 2):
                try:
                    return getattr(_http, method)(*a, **kw)
                except httpx.TransportError as exc:
                    if attempt == 2:
                        r = httpx.Response(599, text=f"{type(exc).__name__}: {exc}", request=httpx.Request(method.upper(), str(a[0])))
                        r.elapsed = __import__("datetime").timedelta(0)
                        return r
                    time.sleep(2)
        return call


c = _Retrying()
fails: list[str] = []
n = 0


def check(name: str, r: httpx.Response, ok=lambda r: True, expect: int | None = None):
    global n
    n += 1
    good = r.status_code == expect if expect else 200 <= r.status_code < 300
    try:
        good = good and ok(r)
    except Exception as exc:  # a broken shape counts as a failure
        good = False
        name += f" ({type(exc).__name__}: {exc})"
    print(("ok  " if good else "FAIL"), f"{r.elapsed.total_seconds() * 1000:6.0f} ms", name, "" if good else f"-> {r.status_code} {r.text[:200]}")
    if not good:
        fails.append(name)
    return r


def J(r):
    return r.json()


t0 = time.time()
check("health", c.get(f"{B}/health"), lambda r: J(r)["ok"])
for p in ("/", "/start", "/app", "/qr", "/?ws=demo", "/static/app.js", "/static/app.css", "/static/tour.js", "/docs",
          "/.well-known/customs-keys.json", "/demo/northwind/"):
    check(f"page {p}", c.get(B + p))
ws = check("new workspace", c.post(f"{B}/v1/workspaces", json={"name": "smoke test"})).json()["workspace"]
q = f"?ws={ws}"

# --- the sales agent, clean and with each fault ---------------------------------------------------------------------
runs = []
for faults in ([], ["typical_prompt"], ["invent_fact"], ["obey_injection"], ["sloppy_crm_write"], ["silent_crm_failure"],
               ["crash_and_retry"], ["invent_fact", "obey_injection"]):
    r = check(f"sales agent {faults or 'clean'}", c.post(f"{B}/v1/runs{q}", json={"prospects": "demo", "faults": faults}),
              lambda r: J(r)["results"])
    runs += r.json().get("results", []) if r.status_code == 200 else []
check("sales agent, event company", c.post(f"{B}/v1/runs{q}", json={"prospects": "event", "faults": []}), lambda r: J(r)["results"])

# replies to the first run
first = next((x for x in runs if x.get("run_id") and any(t.get("step") == "send_email" and t.get("decision") == "clear"
                                                        for t in x.get("trace", []))), None)
if first is None:
    fails.append("no run sent an email to reply to")
if first:
    for sc in ("interested", "referral", "stop", "privacy"):
        check(f"reply: {sc}", c.post(f"{B}/v1/runs/{first['run_id']}/reply{q}", json={"scenario": sc}))
    check("reply: written text", c.post(f"{B}/v1/runs/{first['run_id']}/reply{q}", json={"text": "Can you send pricing first?"}))
    check("run as OpenTelemetry", c.get(f"{B}/v1/runs/{first['run_id']}/otlp{q}"), lambda r: J(r)["resourceSpans"])
    check("evidence", c.get(f"{B}/v1/evidence/{first['run_id']}{q}"))
check("inbound mail (unknown sender)", c.post(f"{B}/v1/inbound{q}", json={"from": "someone@acme.example", "subject": "Re: hi", "body": "Please delete my data."}))

# --- support, payables, content, operations: clean and each fault (a workspace each: runs are capped per hour) -----
def fresh(label: str) -> str:
    return "?ws=" + check(f"new workspace for {label}", c.post(f"{B}/v1/workspaces", json={"name": f"smoke {label}"})).json()["workspace"]


q = fresh("support")
t = check("support tickets", c.get(f"{B}/v1/support/tickets{q}")).json()
for tk in [x["id"] for x in t.get("tickets", [])][:6]:
    check(f"support {tk} clean", c.post(f"{B}/v1/support/runs{q}", json={"ticket": tk, "faults": []}))
for f in t.get("faults", {}):
    tk = (t.get("tickets") or [{"id": "damaged"}])[0]["id"]
    check(f"support fault {f}", c.post(f"{B}/v1/support/runs{q}", json={"ticket": tk, "faults": [f]}))
check("support ledger", c.get(f"{B}/v1/support/ledger{q}"))

q = fresh("payables")
inbox = check("payables inbox", c.get(f"{B}/v1/payables/inbox{q}")).json()
items = [x["id"] for x in (inbox if isinstance(inbox, list) else inbox.get("items", []))]
for it in items:
    check(f"payables {it}", c.post(f"{B}/v1/payables/runs{q}", json={"item": it, "faults": []}))
for f in ("pay_email_account", "pay_twice", "split_payment", "trust_email", "silent_payment_failure"):
    check(f"payables fault {f}", c.post(f"{B}/v1/payables/runs{q}", json={"item": items[0] if items else "clean", "faults": [f]}))
vendors = check("vendors", c.get(f"{B}/v1/payables/vendors{q}")).json()
holds = check("holds waiting for a person", c.get(f"{B}/v1/holds{q}")).json()
for h, label in zip(holds[:2], ("clear", "deny")):
    aid = h.get("action", {}).get("id") or h.get("action_id")
    for who in ("smoke-a@example.com", "smoke-b@example.com"):  # two-person approval needs two different people
        check(f"decide hold {label} ({who})", c.post(f"{B}/v1/holds/{aid}/decide{q}", json={"label": label, "reviewer": who, "note": "smoke test"}))
        if label == "deny" or not any((x.get("action", {}).get("id") or x.get("action_id")) == aid
                                       for x in c.get(f"{B}/v1/holds{q}").json()):
            break  # decided; only a two-person approval still waits for the second person
# the real bank change is waiting for a call to the number on file: record it (the call itself needs Twilio)
check("vendor callback confirmed", c.post(f"{B}/v1/payables/vendors/V-OAKWRIGHT/callback{q}", json={"outcome": "confirmed", "by": "smoke"}))

q = fresh("content")
br = check("content briefs", c.get(f"{B}/v1/content/briefs{q}")).json()
for b in [x["id"] for x in br.get("briefs", [])]:
    check(f"content {b}", c.post(f"{B}/v1/content/runs{q}", json={"brief": b, "faults": []}))
for f in br.get("faults", {}):
    check(f"content fault {f}", c.post(f"{B}/v1/content/runs{q}", json={"brief": br["briefs"][0]["id"], "faults": [f]}))

q = fresh("operations")
jb = check("records jobs", c.get(f"{B}/v1/records/jobs{q}")).json()
for j in [x["id"] for x in jb.get("jobs", [])]:
    check(f"operations {j}", c.post(f"{B}/v1/records/runs{q}", json={"job": j, "faults": []}))
for f in jb.get("faults", {}):
    check(f"operations fault {f}", c.post(f"{B}/v1/records/runs{q}", json={"job": jb["jobs"][0]["id"], "faults": [f]}))
check("warehouse table", c.get(f"{B}/v1/records/inventory{q}"))

# --- review: decide holds both ways; the vendor callback (in the sales workspace) ------------------------------------
q = f"?ws={ws}"

# rollback of a CRM write
crm = next((s for x in runs for s in x.get("trace", []) if s.get("step") == "crm_upsert" and s.get("decision") == "clear"), None)
if crm and crm.get("action_id"):
    check("rollback a CRM write", c.post(f"{B}/v1/actions/{crm['action_id']}/rollback{q}", json={"reason": "smoke", "by": "smoke"}))

# --- privacy -----------------------------------------------------------------------------------------------------------
check("data read: support", c.post(f"{B}/v1/data/read{q}", json={"agent_id": "support-agent", "purpose": "support", "email": "jo.alvarez@gmail.com"}))
check("data read refused: wrong purpose", c.post(f"{B}/v1/data/read{q}", json={"agent_id": "gtm-agent", "purpose": "support", "email": "jo.alvarez@gmail.com"}),
      lambda r: J(r)["decision"] == "deny")
check("receipt", c.get(f"{B}/v1/subjects/dana@northwind.example/receipt{q}"))
check("access export", c.get(f"{B}/v1/subjects/dana@northwind.example/export{q}"))
for kind in ("access", "erasure", "opt_out"):
    r = check(f"privacy request {kind}", c.post(f"{B}/v1/privacy/requests{q}", json={"email": "dana@northwind.example", "kind": kind, "text": "smoke"}))
    rid = r.json().get("id") if r.status_code == 200 else None
    if rid and kind != "opt_out":
        check(f"verify {kind}", c.post(f"{B}/v1/privacy/requests/{rid}/verify{q}"))
    if rid:
        check(f"carry out {kind}", c.post(f"{B}/v1/privacy/requests/{rid}/fulfil{q}"))
check("privacy requests", c.get(f"{B}/v1/privacy/requests{q}"))
check("retention sweep", c.post(f"{B}/v1/privacy/retention{q}&days=30"))
check("erase a person", c.post(f"{B}/v1/subjects/sam.okafor@outlook.com/erase{q}"))
check("record of processing", c.get(f"{B}/v1/privacy/ropa{q}"), lambda r: J(r)["activities"] and J(r)["risk"])
check("record of processing, Markdown", c.get(f"{B}/v1/privacy/ropa{q}&format=md"), lambda r: r.text.startswith("# Record"))

# --- rules ---------------------------------------------------------------------------------------------------------------
pol = check("rules", c.get(f"{B}/v1/policy{q}")).text
check("preview a change", c.post(f"{B}/v1/policy/preview{q}", content=pol.replace("daily_send_cap_per_agent: 50", "daily_send_cap_per_agent: 40")))
check("save a change", c.put(f"{B}/v1/policy{q}&confirm=true&note=smoke&author=smoke",
                             content=pol + "\nretention_days: 365\naudit_export:\n  url: https://postman-echo.com/post\n"))
check("rule history", c.get(f"{B}/v1/policy/versions{q}"), lambda r: len(J(r)) >= 2)
check("a version with its diff", c.get(f"{B}/v1/policy/versions/2{q}"), lambda r: J(r)["diff_from_previous"])
check("record of processing, what changed", c.get(f"{B}/v1/privacy/ropa{q}"), lambda r: J(r)["changes_since_previous"]["changes"])
check("rule suggestions", c.get(f"{B}/v1/rules/suggestions{q}"))
check("watch only on", c.post(f"{B}/v1/shadow{q}", json={"agents": ["content-agent"]}))
check("watch-only report", c.get(f"{B}/v1/shadow{q}"))
check("watch only off", c.post(f"{B}/v1/shadow{q}", json={"agents": ["content-agent"], "on": False}))
check("restore version 1", c.post(f"{B}/v1/policy/versions/1/restore{q}&confirm=true&author=smoke"))
check("put the export back", c.put(f"{B}/v1/policy{q}&confirm=true&note=smoke",
                                    content=pol + "\naudit_export:\n  url: https://postman-echo.com/post\n"))

# --- audit export, keys, alerts, the record -----------------------------------------------------------------------------
check("export secret", c.post(f"{B}/v1/audit/export/secret{q}"), lambda r: J(r)["secret"].startswith("whsec_"))
check("export send now", c.post(f"{B}/v1/audit/export/test{q}"))
time.sleep(3)
check("export delivered", c.get(f"{B}/v1/audit/export{q}"), lambda r: J(r)["delivered_through"] > 0 and not J(r)["last_error"])
key = check("api key (agent scope)", c.post(f"{B}/v1/keys{q}", json={"name": "smoke", "scope": "agent"}),
            lambda r: J(r)["key"].startswith("cus_ag_")).json()
check("agent key blocked from shadow", c.post(f"{B}/v1/shadow", json={"agents": ["*"], "on": True},
      headers={"authorization": f"Bearer {key['key']}"}), expect=403)
check("api keys", c.get(f"{B}/v1/keys{q}"))
if key.get("prefix"):
    check("revoke key", c.delete(f"{B}/v1/keys/{key['prefix']}{q}"))
check("live PII mask preview", c.post(f"{B}/v1/privacy/mask-preview",
      json={"text": "Hi Jo Alvarez, card 4111 1111 1111 1111, SSN 123-45-6789", "names": ["Jo Alvarez"]}),
      lambda r: J(r)["token_count"] >= 3 and "4111" not in J(r)["masked"])
check("alerts", c.get(f"{B}/v1/alerts{q}"))
check("record", c.get(f"{B}/v1/audit{q}&limit=60"))
check("record verifies", c.get(f"{B}/v1/audit/verify{q}"), lambda r: J(r)["ok"])
for p in ("runs", "conversations", "outbox", "contacts", "value", "process-map", "eval-cases", "workspace", "me", "members"):
    check(p, c.get(f"{B}/v1/{p}{q}"))
check("golden evals", c.get(f"{B}/v1/evals/golden{q}"))
check("real-draft evals", c.get(f"{B}/v1/evals/real{q}"))
check("reply evals", c.get(f"{B}/v1/evals/replies{q}"))
check("signed clearance", c.post(f"{B}/v1/inspect{q}", json={"tool": "send_email", "agent_id": "gtm-agent", "subject": "Hi",
      "recipient": {"email": "dana@northwind.example", "company_domain": "northwind.example"}, "body": "Worth a call?"}),
      lambda r: J(r)["decision"] in ("clear", "amend", "hold", "deny"))
check("MCP endpoint + privacy tools", c.post(f"{B}/mcp/{q}", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                             headers={"Accept": "application/json, text/event-stream"}),
      lambda r: "read_person_data" in r.text and "verify_clearance" in r.text)

# --- the shared workspaces people open from the start page ----------------------------------------------------------------
check("front door rulings", c.get(f"{B}/v1/showcase"),
      lambda r: {x["id"]: x["verdict"]["decision"] for x in J(r)["cases"]} == {"refund": "deny", "fact": "amend", "clean": "clear",
                                                                              "card": "deny", "planted": "deny", "optout": "deny"})
check("live email check", c.post(f"{B}/v1/gtm/live-check{q}", json={"url": f"{B}/demo/northwind/", "to_email": "dana@northwind.example",
      "to_name": "Dana", "body": "Hi Dana,\nCongrats on the $40M Series B.\nWorth a call?"}),
      lambda r: J(r)["verdict"]["decision"] != "clear" and J(r)["evidence_chars"] > 0)
judges = check("judges", c.get(f"{B}/v1/judges")).json()
for w in ["demo", "sample"] + [j["workspace"] for j in judges]:
    for p in ("workspace", "runs", "holds", "audit/verify", "value", "privacy/ropa", "policy/versions", "conversations", "process-map"):
        check(f"{w}: {p}", c.get(f"{B}/v1/{p}?ws={w}"))

print(f"\n{n - len(fails)} of {n} checks passed in {time.time() - t0:.0f} s")
if fails:
    print("FAILED:\n  " + "\n  ".join(fails))
    sys.exit(1)
