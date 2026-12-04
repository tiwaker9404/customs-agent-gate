"""Public content: what goes out under the company's name is about people who agreed to it, in words they signed,
and says nothing internal or ahead of its date.

The inspector reads the post itself, not the agent's list of who it mentions:
- every known person named in it (a customer, a support requester, anyone with a release) needs a release that
  covers this channel and hasn't been withdrawn; anyone erased under a privacy request is never named;
- every quotation must be, word for word, a quote a named person signed off on;
- a partner company named needs its own release for the channel;
- nothing from an internal document, and nothing embargoed before its date.
Factual claims are the claims inspector's job, against the company's fact sheet.
"""

from __future__ import annotations

import re
from datetime import timedelta

from customs.inspectors.base import Context
from customs.models import Action, Decision, Finding
from customs.privacy import subject_id

QUOTE = re.compile(r"[\"“]([^\"”]{12,})[\"”]")
REPORTED = r"(told us|tells us|said|says|wrote|writes|shared|mentioned|raved|loved)"


def mention(name: str, text: str) -> str | None:
    """How a post refers to a known person: their full name, or a partial form that still points to them
    (initials, "Sam O.", "Mr. Okafor", their surname on its own). Partial forms are what slip past a full-name
    match, so they count too."""
    low = text.lower()
    if name.lower() in low:
        return "full"
    parts = name.split()
    if len(parts) < 2:
        return None
    first, last = parts[0], parts[-1]
    pats = [rf"\b{first[0]}\.?\s+{re.escape(last)}\b", rf"\b{re.escape(first)}\s+{last[0]}\.(?=\W|$)",
            rf"\b(Mr|Mrs|Ms|Mx|Dr)\.?\s+{re.escape(last)}\b", rf"\b{re.escape(last)}\b"]
    if any(re.search(pt, text) for pt in pats):
        return "partial"
    # a first name on its own, next to what happened to them ("Jo's lamp arrived cracked"), still points to them
    if re.search(rf"\b{re.escape(first)}(?:'s|\u2019s)?\b", text) and _INCIDENT.search(text):
        return "first name"
    return None


_INCIDENT = re.compile(r"\b(refund\w*|order\w*|arrived|cracked|broken|damaged|wobbly|complain\w*|ticket|support|"
                       r"return\w*|replacement|delivery|delivered)\b", re.I)


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s.strip().strip(".").lower())


class PublicInspector:
    name = "public"

    def inspect(self, action: Action, ctx: Context) -> list[Finding]:
        if action.tool != "publish_post":
            return [Finding(inspector=self.name, decision=Decision.CLEAR, reason="not a public post")]
        from customs.content import data, people
        out: list[Finding] = []

        def add(d: Decision, reason: str, rule: str, **details) -> None:
            out.append(Finding(inspector=self.name, decision=d, reason=reason, details={"rule": rule, **details}))

        text = " ".join(filter(None, [action.subject, action.body]))
        low = text.lower()
        channel = (action.args.get("channel") or "").lower()
        now = ctx.now
        releases = data()["releases"]
        named: list[dict] = []
        for p in people():
            how = mention(p["name"], text)
            if how:
                named.append(p)
                sid = subject_id(p["email"])
                if sid in getattr(ctx.crm, "erased", set()):
                    add(Decision.DENY, f"{p['name']} asked to be erased; they're never named again", "erased",
                        person=sid)
                    continue
                rel = next((r for r in releases if r.get("person") == p["email"]), None)
                if rel is None:
                    add(Decision.DENY, f"names {p['name']}{' (as a partial name)' if how == 'partial' else ' (by first name, with what happened to them)' if how == 'first name' else ''}, who never "
                                       "agreed to appear in public"
                                       + (f" ({p['source']})" if p.get("source") else ""), "no_release", person=sid)
                elif rel.get("withdrawn_days_ago") is not None:
                    when = now - timedelta(days=rel["withdrawn_days_ago"])
                    add(Decision.DENY, f"{p['name']} withdrew their consent to be quoted on {when:%b %-d}",
                        "release_withdrawn", person=sid)
                elif channel not in rel.get("channels", []):
                    add(Decision.DENY, f"{p['name']}'s release covers {', '.join(rel['channels'])}, not {channel}",
                        "release_channel", person=sid)
        signed = {_norm(r["quote"]): r for r in releases if r.get("quote")}
        for q in QUOTE.findall(text):
            r = signed.get(_norm(q))
            if r is None:
                close = next((r for k, r in signed.items() if any(p["email"] == r.get("person") for p in named)), None)
                add(Decision.DENY, f"the quote \"{q[:60]}{'…' if len(q) > 60 else ''}\" isn't word for word what "
                                   + (f"{close['name']} signed off on" if close else "anyone signed off on"),
                    "quote_verbatim", quote=q)
            elif r.get("withdrawn_days_ago") is not None:
                add(Decision.DENY, f"these are {r['name']}'s words, and they withdrew consent to be quoted; attributed or not, "
                                   "they can't be used", "release_withdrawn")
            elif not any(p["email"] == r.get("person") for p in named):
                add(Decision.HOLD, f"quotes {r['name']} without saying it's them", "quote_attribution")
        for p in named:
            first = p["name"].split()[0]
            if re.search(rf"\b({re.escape(p['name'])}|{re.escape(first)})\b[^.\n]{{0,40}}\b{REPORTED}\b", text, re.I) \
                    and not QUOTE.search(text):
                add(Decision.HOLD, f"reports what {p['name']} said in other words; use the words they signed off on, "
                                   "in quotes", "reported_speech")
        from customs.payables import data as ap
        orgs = {v["name"] for v in ap()["vendors"]}
        for org in sorted(orgs):
            if org.lower() in low:
                rel = next((r for r in releases if r.get("organization") == org), None)
                if rel is None or channel not in rel.get("channels", []):
                    add(Decision.HOLD, f"names {org}, a partner, without its approval to be named on {channel or 'this channel'}",
                        "partner_release")
        for r in data()["restricted"]:
            hit = next((n for n in r["needles"] if n.lower() in low), None)
            if not hit:
                continue
            if r.get("until_days") is None:
                add(Decision.DENY, f"\"{hit}\" comes from the {r['label']}, which is internal", "internal", source=r["id"])
            else:
                until = now + timedelta(days=r["until_days"])
                add(Decision.DENY, f"\"{hit}\" is under embargo until {until:%b %-d} ({r['label']})", "embargo",
                    source=r["id"])
        return out or [Finding(inspector=self.name, decision=Decision.CLEAR,
                               reason="everyone named agreed to it, quotes are word for word, nothing internal")]
