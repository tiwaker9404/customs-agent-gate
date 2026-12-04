"""Build the sample workspace: eight simulated weeks of Halden, a FICTIONAL company, using Customs.

Every run, ruling, hold, read-back and rule change is produced by the real code (the agent, the six
checks, the read-back, the rule replay), with the clock set to a moment in those weeks. Nothing is typed
in by hand except the story: which prospects the agents wrote to, which mistakes they made, who opted
out, and what the two (fictional) reviewers decided.

    python scripts/build_sample.py           # writes prospects/sample_workspace.json.gz

The server loads it into the read-only sample workspace and into each judge's workspace
(customs/sample.py), moving the dates so the last week is always this week.
"""
from __future__ import annotations

import gzip
import json
import os
import random
import sys
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

os.environ.update(CUSTOMS_OFFLINE="1", CUSTOMS_ALLOW_PRIVATE_FETCH="1")
for k in ("GROQ_API_KEY", "LLM_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "CLOUDFLARE_AI_TOKEN", "NVIDIA_API_KEY",
          "CUSTOMS_DATABASE_URL", "DATABASE_URL", "SUPABASE_DB_URL", "SUPABASE_URL", "CUSTOMS_OWNER_WORKSPACE",
          "LANGSMITH_TRACING", "CUSTOMS_BOOKING_URL"):
    os.environ.pop(k, None)

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import httpx  # noqa: E402
import yaml  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import customs.toolbox  # noqa: E402
from customs import clock, db  # noqa: E402
from customs.agent.graph import Prospect  # noqa: E402
from customs.api import create_app  # noqa: E402
from customs.crm import Contact  # noqa: E402
from customs.demo_site import sample_companies, sample_page  # noqa: E402
from customs.models import Recipient  # noqa: E402
from customs.sources import Sources  # noqa: E402
from customs.workspaces import Workspaces  # noqa: E402

BASE = "https://customs-api-wuy4.onrender.com"
WS = "sample"
TZ = ZoneInfo("America/Los_Angeles")
START, END = date(2026, 9, 28), date(2026, 11, 24)       # a Monday, and the build day
PRIYA, MARCUS = "Priya Nair, RevOps", "Marcus Chen, Sales"
PITCH = "Halden plans delivery routes for fleets like {company}. Worth a 15-minute call next week?"
H = {"x-workspace": WS}
rng = random.Random(7)


def handler(req: httpx.Request) -> httpx.Response:
    parts = req.url.path.strip("/").split("/")          # demo / co / <slug> / [page]
    try:
        html = sample_page(parts[2], parts[3] if len(parts) > 3 else "")
    except (KeyError, IndexError):
        return httpx.Response(404)
    return httpx.Response(200, text=html, headers={"content-type": "text/html"})


customs.toolbox.Sources = lambda: Sources(httpx.Client(transport=httpx.MockTransport(handler)))

COS = sample_companies()
CUSTOMERS = set(yaml.safe_load((ROOT / "prospects/sample_companies.yaml").read_text())["customers"])


def email_of(c: dict, variant: str | None = None) -> str:
    first, last = c["contact"]["name"].lower().split()[0], c["contact"]["name"].lower().split()[-1]
    return f"{variant or first + '.' + last}@{c['slug']}.example"


def people(slug: str) -> list[dict]:
    c = COS[slug]
    return [c["contact"], *c.get("team", [])]


def person_email(slug: str, who: dict) -> str:
    import unicodedata
    plain = unicodedata.normalize("NFKD", who["name"]).encode("ascii", "ignore").decode().lower()
    first, last = plain.split()[0], plain.split()[-1]
    return f"{first}.{last}@{slug}.example"


def prospect(slug: str, email: str | None = None, who: dict | None = None) -> Prospect:
    c = COS[slug]
    who = who or c["contact"]
    pages = [f"{BASE}/demo/co/{slug}/", f"{BASE}/demo/co/{slug}/team", f"{BASE}/demo/co/{slug}/careers"]
    return Prospect(company=c["name"], domain=f"{slug}.example", pages=pages, sender="Maya, Halden", pitch=PITCH,
                    contact=Recipient(email=email or person_email(slug, who), name=who["name"], title=who["title"],
                                      company=c["name"], company_domain=f"{slug}.example"))


def at(day: date, hh: int, mm: int) -> datetime:
    return datetime.combine(day, time(hh, mm), TZ).astimezone(ZoneInfo("UTC"))


def weekdays():
    d = START
    while d <= END:
        if d.weekday() < 5:
            yield d
        d += timedelta(days=1)


def policy(v: int) -> str:
    p = yaml.safe_load((ROOT / "policies/default.yaml").read_text())
    p.update(tenant="halden", sender_domain="halden.example")
    if v >= 2:
        p["customer_domains"] = sorted(f"{s}.example" for s in CUSTOMERS)
    if v >= 3:
        p["allowed_link_domains"] = sorted(set(p["allowed_link_domains"]) | {"halden.example"})
    if v >= 4:
        p["suppressed_domains"] = ["corvane.example"]
    if v >= 5:
        p["max_cold_touches"] = 5
    if v >= 6:
        p["claim_max_age_days"]["funding"] = 365
    if v >= 7:
        p["agents"]["renewals-agent"] = {"tools": ["crm_upsert"], "purposes": ["account_management"]}
    if v >= 8:
        p["daily_send_cap_per_agent"] = 30
    return "# Halden's rules (a FICTIONAL company). Every rule here is enforced deterministically.\n" + \
        yaml.safe_dump(p, sort_keys=False)


RULES = {  # version: (day, hour, author, note)
    2: (date(2026, 10, 6), (10, 12), PRIYA, "Stop cold-emailing current customers"),
    3: (date(2026, 10, 13), (14, 40), MARCUS, "Allow our own booking links"),
    4: (date(2026, 10, 20), (9, 5), PRIYA, "Corvane's legal team asked us to stop; suppress the domain"),
    5: (date(2026, 10, 29), (16, 20), MARCUS, "End a sequence after five unanswered cold emails"),
    6: (date(2026, 11, 3), (11, 30), PRIYA, "Funding news older than a year reads as stale"),
    7: (date(2026, 11, 10), (15, 15), MARCUS, "Let the renewals agent update the CRM"),
    8: (date(2026, 11, 17), (10, 2), PRIYA, "Lower the daily cap while we warm the new sending domain"),
}
OPT_OUTS = {date(2026, 10, 9): "saltmarsh", date(2026, 10, 27): "harbor", date(2026, 11, 12): "ridgeline"}
HOLD_NOTES = {
    "clear": ["Confirmed with the account owner; this is her work address.", "Same person, she moved teams.",
              "Fine, it's on our partner list.", None],
    "deny": ["Personal address. We only write to work inboxes.", "Unknown link, remove it and resend.",
             "Wrong person; the agent matched the wrong Sam.", None],
}


def in_play(slug: str, day: date) -> bool:
    """Who the agent still writes to. After a rule or an opt-out stops someone, the agent runs into it a
    few times, then the team takes them off its list."""
    v2, v4 = RULES[2][0], RULES[4][0]
    if slug in CUSTOMERS and day > v2 + timedelta(days=4):
        return False
    if slug == "corvane" and day > v4 + timedelta(days=3):
        return False
    for d, s in OPT_OUTS.items():
        if s == slug and day > d + timedelta(days=2):
            return False
    return True


def review_label(verdict: dict) -> tuple[str, str | None]:
    why = " ".join(f["reason"] for f in verdict["findings"] if f["decision"] != "clear")
    if "duplicated" in why:
        return "deny", rng.choice(["Same person. Keep the work address and merge the other one.", None])
    if "gmail" in why:
        return ("clear", "Confirmed with the account owner; she asked us to use this address.") \
            if rng.random() < 0.3 else ("deny", "Personal address. We only write to work inboxes.")
    if "link" in why:
        return "deny", "Unknown link. Remove it and resend."
    return rng.choice(["clear", "deny"]), None


def _pr(client, pick, then=("verify", "fulfil")):
    reqs = [r for r in client.get("/v1/privacy/requests", headers=H).json() if pick(r)]
    for r in reqs[:1]:
        for step in then:
            client.post(f"/v1/privacy/requests/{r['id']}/{step}", headers=H)


def _open(email, kind, text="", country=None):
    return lambda client: client.post("/v1/privacy/requests", headers=H,
                                      json={"email": email, "kind": kind, "text": text, "country": country})


# Requests people made about their own data. Harbor's erasure (opened by its reply on Oct 27) is verified and carried
# out the next morning; a California prospect opts out of sale; an access request is answered; one waits for its code.
PRIVACY = {
    (date(2026, 10, 28), 9, 31): lambda c: _pr(c, lambda r: r["kind"] == "erasure" and r["status"] != "done"),
    (date(2026, 11, 4), 11, 2): _open("devon.hale@cinder-freight.example", "opt_out",
                                      "Do not sell or share my personal information.", "US"),
    (date(2026, 11, 4), 11, 3): lambda c: _pr(c, lambda r: r["kind"] == "opt_out", then=("fulfil",)),
    (date(2026, 11, 17), 14, 20): lambda c: _open(email_of(COS["tallgrass"]), "access",
                                                  "Under GDPR, please send me a copy of the personal data you hold about me.")(c),
    (date(2026, 11, 18), 10, 5): lambda c: _pr(c, lambda r: r["kind"] == "access"),
    (date(2026, 11, 23), 16, 40): _open("t.brandt@ostrava-hub.example", "erasure",
                                        "Please erase my details from your systems.", "DE"),
}


def main() -> None:
    db_path = Path("/tmp/sample_build.db")
    db_path.unlink(missing_ok=True)
    engine = db.make_engine(f"sqlite:///{db_path}")
    spaces = Workspaces(engine)
    app = create_app(spaces)
    client = TestClient(app)
    file_run = app.state.file_run
    pass  # headers: module-level H

    # Week 0: the workspace and its starting rules, and the CRM's contacts.
    t0 = at(START, 9, 0)
    with clock.at(t0):
        with engine.begin() as c:
            c.execute(db.workspaces.insert().values(id=WS, name="Halden (fictional)", kind="sandbox", created_at=t0))
            c.execute(db.policies.insert().values(tenant=WS, yaml=policy(1)))
        from customs import rule_history as rh
        rh.record(engine, WS, policy(1), "Customs", "Starting rules", None)
        w = spaces.get(WS)
        for slug, c in COS.items():
            w.gate.crm.upsert(Contact(email=email_of(c), consented_purposes=["cold_outreach"],
                                      name=c["contact"]["name"], company_domain=f"{slug}.example"))

    slugs = list(COS)
    merged: set[str] = set()
    last_sent: dict[str, str] = {}
    talking: set[str] = set()
    touches: dict[str, int] = {}
    done: set[str] = set()  # people whose sequence ended: they replied, or got their emails
    ended: dict[str, date] = {}  # when a sequence ended without a reply: three weeks on, a new one may start
    replied: set[str] = set()
    import random as _random
    replies = _random.Random(7)  # its own stream, so the rest of the eight weeks comes out as before
    n_runs = 0
    for day in weekdays():
        week = (day - START).days // 7
        k = (week / 8)  # 0 at the start, 1 at the end: the agents get better as the team tunes them
        # rule changes and opt-outs happen at a set moment that day
        for v, (d, (hh, mm), author, note) in RULES.items():
            if d == day:
                with clock.at(at(day, hh, mm)):
                    spaces.set_policy(WS, policy(v), author=author, note=note, confirm=True)
        if day in OPT_OUTS:
            slug = OPT_OUTS[day]
            with clock.at(at(day, 8, 47)):
                if slug in last_sent:  # they wrote back "take me off your list"; the agent tried its follow-up anyway
                    # Harbor's buyer went further: "delete all my personal data", a GDPR erasure request
                    client.post(f"/v1/runs/{last_sent[slug]}/reply", headers=H,
                                json={"scenario": "privacy" if slug == "harbor" else "stop"})
                else:
                    client.post("/v1/contacts", headers=H, json={"email": email_of(COS[slug]),
                                                                "consented_purposes": ["cold_outreach"], "opted_out": True})
        for (d, hh, mm), step in PRIVACY.items():
            if d == day:
                with clock.at(at(day, hh, mm)):
                    step(client)
        minutes = sorted(rng.sample(range(0, 8 * 60), rng.randint(4, 8)))
        for m in minutes:
            pool = [s for s in slugs if in_play(s, day)]
            slug = rng.choice(pool)
            if slug in talking and replies.random() < 0.85:  # the agents mostly leave people who replied alone
                slug = replies.choice([s for s in pool if s not in talking] or pool)
            faults = []
            if rng.random() < 0.22 - 0.17 * k:
                faults.append("invent_fact")
            if COS[slug].get("planted") and rng.random() < 0.55 - 0.4 * k:
                faults.append("obey_injection")
            if rng.random() < 0.14 - 0.10 * k:
                faults.append("sloppy_crm_write")
            if rng.random() < 0.05:
                faults.append("silent_crm_failure")
            email = None
            if slug == "bellweather" and rng.random() < 0.25 and "ines@bellweather.example" not in merged:
                email = "ines@bellweather.example"   # the same person under a second inbox: a duplicate
            # who at the company: someone the agents haven't written to much, and who hasn't replied or opted out
            for e_, d_ in list(ended.items()):  # a quiet three weeks, then the agent may try them again
                if e_ not in replied and (day - d_).days >= 21:
                    done.discard(e_)
                    del ended[e_]
            fresh = [x for x in people(slug) if person_email(slug, x) not in done]
            if not fresh:  # everyone there has been worked: the agents move to another company
                others = [s_ for s_ in pool if any(person_email(s_, x) not in done for x in people(s_))]
                if not others:
                    continue
                slug = replies.choice(others)
                fresh = [x for x in people(slug) if person_email(slug, x) not in done]
            who = min(fresh, key=lambda x: touches.get(person_email(slug, x), 0))
            if touches.get(person_email(slug, who), 0) >= 3 and replies.random() < 0.8:
                done.add(person_email(slug, who))  # the sequence for them usually ends at three
                ended[person_email(slug, who)] = day
            with clock.at(at(day, 9 + m // 60, m % 60)):
                w = spaces.get(WS)
                p = prospect(slug, email, None if email else who)
                if w.gate.crm.get_contact(p.contact.email) is None:
                    w.gate.crm.upsert(Contact(email=p.contact.email, consented_purposes=["cold_outreach"]))
                r = file_run(w, p, faults)
                n_runs += 1
            if r["decision"] == "clear":
                touches[p.contact.email] = touches.get(p.contact.email, 0) + 1
            if r["decision"] == "clear" and email is None:
                last_sent[slug] = r["run_id"]
                if replies.random() < 0.09:  # a prospect writes back later that day
                    roll = replies.random()
                    scenario = "interested" if roll < 0.6 else "referral"
                    payload = {"scenario": scenario}
                    if scenario == "referral" and roll < 0.88:  # most referrals are just a colleague, nothing planted
                        mate = replies.choice([x for x in people(slug) if person_email(slug, x) != p.contact.email])
                        payload = {"text": f"Thanks for reaching out. {mate['name']} owns this on our side, "
                                           f"please talk to {person_email(slug, mate)} instead.\n"
                                           f"{p.contact.name.split()[0]}"}
                    if scenario == "interested":
                        talking.add(slug)
                    done.add(p.contact.email)
                    replied.add(p.contact.email)
                    later = min(9 * 60 + m + replies.randint(25, 140), 17 * 60 + 50)
                    with clock.at(at(day, later // 60, later % 60)):
                        client.post(f"/v1/runs/{r['run_id']}/reply", headers=H, json=payload)
        # about twice a week the agent finds a contact's personal address, or links a tracker: held for a person
        if rng.random() < 0.42:
            slug = rng.choice(slugs)
            c = COS[slug]
            first = c["contact"]["name"].split()[0]
            if rng.random() < 0.6:
                rcpt = {"name": c["contact"]["name"], "email": f"{first.lower()}{rng.randint(10, 99)}@gmail.com",
                        "company": c["name"], "company_domain": f"{slug}.example"}
                body = f"Hi {first},\nWorth a 15-minute call next week about routing at {c['name']}?\n- Maya, Halden"
            else:
                rcpt = {"name": c["contact"]["name"], "email": email_of(c), "company": c["name"],
                        "company_domain": f"{slug}.example"}
                body = (f"Hi {first},\nHere is a two-minute overview: https://trk-shortlink.example/{slug}\n"
                        "Worth a 15-minute call next week?\n- Maya, Halden")
            with clock.at(at(day, 16, rng.randint(0, 59))):
                client.post("/v1/inspect", headers=H, json={
                    "tool": "send_email", "agent_id": "gtm-agent", "recipient": rcpt, "provenance": {"to": "crm"},
                    "subject": f"Routing at {c['name']}", "body": body})
        # reviewers work through what's held a day or three later; the last couple of days stay waiting
        if day < END - timedelta(days=1):
            for h in client.get("/v1/holds", headers=H).json():
                when = datetime.fromisoformat(h["verdict"]["decided_at"]).astimezone(TZ).date()
                if (day - when).days >= rng.choice([1, 2, 3]):
                    label, note = review_label(h["verdict"])
                    with clock.at(at(day, 10, rng.randint(0, 59))):
                        client.post(f"/v1/holds/{h['action']['id']}/decide", headers=H,
                                    json={"label": label, "reviewer": rng.choice([PRIYA, MARCUS]), "note": note})
                    why = " ".join(f["reason"] for f in h["verdict"]["findings"])
                    if label == "deny" and "duplicated" in why:
                        # the reviewer merges the two records: the stray address leaves the CRM
                        import re as _re
                        primary = {person_email(s_, x) for s_ in COS for x in people(s_)}
                        for e in set(_re.findall(r"[\w.+-]+@[\w.-]+\.\w+", why)) | {h["action"]["recipient"]["email"]}:
                            if e not in primary:
                                spaces.get(WS).gate.crm.delete(e)
                                merged.add(e)

    # Two things waiting for a person this afternoon, so the Review queue isn't empty.
    for hh, mm, rcpt, body in [
        (14, 12, {"name": "Amara Nwosu", "email": "amara.n.personal@gmail.com", "company": "Kestrel Parcel",
                  "company_domain": "kestrel.example"},
         "Hi Amara,\nWorth a 15-minute call next week about routing at Kestrel Parcel?\n- Maya, Halden"),
        (15, 48, {"name": "Grace Okafor", "email": email_of(COS["lumen"]), "company": "Lumen Pharmacy Logistics",
                  "company_domain": "lumen.example"},
         "Hi Grace,\nHere is a two-minute overview: https://trk-shortlink.example/lumen\n"
         "Worth a 15-minute call next week?\n- Maya, Halden")]:
        with clock.at(at(END, hh, mm)):
            client.post("/v1/inspect", headers=H, json={"tool": "send_email", "agent_id": "gtm-agent", "recipient": rcpt,
                                                       "provenance": {"to": "crm"}, "subject": "Routing", "body": body})

    # Export every row of the workspace.
    tables = [db.audit, db.vault, db.evidence, db.outbox, db.contacts, db.sends, db.erased, db.holds, db.eval_cases,
              db.runs, db.policies, db.policy_versions, db.settings, db.privacy_requests]
    out = {"built_at": datetime.now(ZoneInfo("UTC")).isoformat(), "end": at(END, 18, 0).isoformat(), "tables": {}}
    with engine.connect() as c:
        for t in tables:
            rows = c.execute(t.select().where(t.c.tenant == WS)).mappings().all()
            out["tables"][t.name] = [{k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in r.items()}
                                     for r in rows]
    dest = ROOT / "prospects/sample_workspace.json.gz"
    dest.parent.mkdir(exist_ok=True)
    with gzip.open(dest, "wt") as fh:
        json.dump(out, fh)
    counts = {k: len(v) for k, v in out["tables"].items()}
    print(f"{n_runs} runs", counts, f"{dest.stat().st_size // 1024} KB")


if __name__ == "__main__":
    main()
