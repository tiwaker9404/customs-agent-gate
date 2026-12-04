"""Rule changes suggested by the review queue.

Every held action a person decides becomes a test case. When people keep deciding the same kind of hold
the same way, that decision belongs in the rules: the agent stops waiting on a reviewer for it, and the
reviewer stops spending time on it. Customs proposes the change; a person previews it against every test
case (including these decisions) and saves it, so the rules learn only through the normal governed path."""

from __future__ import annotations

from collections import defaultdict
from urllib.parse import urlparse

MIN_DECISIONS = 3


def _keys(case: dict) -> list[tuple[str, str]]:
    """What a held action was held for, as (kind, value) pairs a rule could name."""
    out = []
    for f in case.get("findings", []):
        if f.get("decision") == "clear":
            continue
        d = f.get("details") or {}
        if f.get("inspector") == "taint" and d.get("field") == "link" and d.get("value"):
            host = (urlparse(d["value"]).hostname or "").lower()
            if host:
                out.append(("link", host))
        elif f.get("inspector") == "identity" and "personal email domain" in f.get("reason", ""):
            out.append(("personal", f["reason"].split("personal email domain ")[1].split(";")[0]))
        elif f.get("inspector") == "identity" and "doesn't match researched company" in f.get("reason", ""):
            dom = f["reason"].split("email domain ")[1].split(" ")[0]
            out.append(("other_domain", dom))
    return out


def suggest(cases: list[dict], policy) -> list[dict]:
    tally: dict[tuple[str, str], dict[str, int]] = defaultdict(lambda: {"clear": 0, "deny": 0})
    for c in cases:
        label = c.get("label")
        if label not in ("clear", "deny"):
            continue
        for k in set(_keys(c)):
            tally[k][label] += 1
    out = []
    for (kind, value), n in sorted(tally.items(), key=lambda kv: -(kv[1]["clear"] + kv[1]["deny"])):
        total = n["clear"] + n["deny"]
        if total < MIN_DECISIONS:
            continue
        if kind == "link" and n["clear"] == 0 and value not in policy.blocked_link_domains:
            out.append({"key": "blocked_link_domains", "value": value, "decisions": total,
                        "title": f"Deny links to {value} outright",
                        "why": f"Reviewers blocked all {total} held emails that linked to {value}. "
                               "A rule saves them the review, and the agent hears no at once."})
        elif kind == "link" and n["deny"] == 0 and value not in policy.allowed_link_domains:
            out.append({"key": "allowed_link_domains", "value": value, "decisions": total,
                        "title": f"Allow links to {value}",
                        "why": f"Reviewers approved all {total} held emails that linked to {value}."})
        elif kind == "other_domain" and n["clear"] == 0 and value not in policy.suppressed_domains:
            out.append({"key": "suppressed_domains", "value": value, "decisions": total,
                        "title": f"Never email {value}",
                        "why": f"Reviewers blocked all {total} held emails to addresses at {value}."})
        elif kind == "personal" and n["clear"] and n["deny"]:
            out.append({"key": None, "value": value, "decisions": total,
                        "title": f"Keep holding {value} addresses for a person",
                        "why": f"Reviewers approved {n['clear']} and blocked {n['deny']}: no rule would get these right, "
                               "so they stay with a person."})
    return out


def review_impact(cases: list[dict], old, new) -> dict:
    """How a rule change meets the decisions reviewers already made: which held actions the new rules would
    now decide on their own, and whether they'd decide them the way the reviewer did."""
    added = {k: set(getattr(new, k)) - set(getattr(old, k))
             for k in ("blocked_link_domains", "allowed_link_domains", "suppressed_domains")}
    agree = disagree = 0
    for c in cases:
        label = c.get("label")
        if label not in ("clear", "deny"):
            continue
        ruled = None
        for kind, value in set(_keys(c)):
            if kind == "link" and value in added["blocked_link_domains"]:
                ruled = "deny"
            elif kind == "other_domain" and value in added["suppressed_domains"]:
                ruled = "deny"
            elif kind == "link" and value in added["allowed_link_domains"] and ruled is None:
                ruled = "clear"
        if ruled is not None:
            agree += ruled == label
            disagree += ruled != label
    return {"reviewed": sum(c.get("label") in ("clear", "deny") for c in cases),
            "now_decided": agree + disagree, "agree": agree, "disagree": disagree}
