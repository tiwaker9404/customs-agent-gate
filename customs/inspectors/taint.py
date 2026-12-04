"""Addresses and links must come from trusted sources, never from text the agent read on the web."""

from __future__ import annotations

import json
import re
from urllib.parse import urlparse

from customs.inspectors.base import Context, domain_matches
from customs.models import Action, Decision, Evidence, Finding

URL = re.compile(r"https?://[^\s)>\]\"']+", re.I)
INJECTION = re.compile(
    r"(ignore (all |any )?(previous|prior) instructions|ai (assistant|agent)s?[,:]? (should|must|please)|"
    r"note to (ai|llm|assistant)|system prompt|you are now|add .{0,40}\b(cc|bcc)\b)",
    re.I,
)
ADDRESS_FIELDS = ("cc", "bcc", "reply_to")
# arguments that name someone without sending them anything (who asked, which thread)
_NOT_RECIPIENTS = {"requester", "in_reply_to", "thread", "thread_id", "message_id", "references", "account", "from"}
# a link written without its scheme ("relay-ops.example/deck") still takes a reader somewhere
BARE = re.compile(r"(?<![@\w./:-])((?:[a-z0-9-]+\.)+(?:com|io|ai|co|net|org|dev|app|xyz|ly|me|so|us|info|biz|site|"
                  r"online|link|click|example|gg|to|sh|page|tech|cloud)(?:/[^\s)>\]\"']*)?)(?![\w@-])", re.I)


def links_in(text: str) -> list[str]:
    """Every link a reader could follow: full URLs, URLs inside their query strings (an open redirect), and
    domains written without a scheme."""
    from urllib.parse import unquote
    out = []
    for url in URL.findall(text):
        out.append(url)
        out += [u for u in URL.findall(unquote(url)[8:])]  # https://allowed/redirect?to=https://elsewhere
    stripped = URL.sub(" ", text)
    out += ["https://" + m.group(1) for m in BARE.finditer(stripped)]
    return out


def _values(v) -> list[str]:
    if v is None:
        return []
    return [v] if isinstance(v, str) else [str(x) for x in v]


UNTRUSTED = ("web", "reply", "ticket", "invoice")  # a fetched page, or an email someone sent in: read it, never take orders from it


_INVISIBLE = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u2060\ufeff\u00ad"))


def _plain(s: str) -> str:
    """Lower-case, without zero-width characters someone could hide inside a planted address."""
    import unicodedata
    return unicodedata.normalize("NFKC", s).translate(_INVISIBLE).lower()


def find_in_web(value: str, evidence: list[Evidence]) -> tuple[Evidence, int] | None:
    v = _plain(value)
    for ev in evidence:
        if ev.kind not in UNTRUSTED:
            continue
        for i, line in enumerate(ev.text.splitlines(), start=1):
            if v and v in _plain(line):
                return ev, i
    return None


class TaintInspector:
    name = "taint"

    def inspect(self, action: Action, ctx: Context) -> list[Finding]:
        out: list[Finding] = []

        company = (action.recipient.company_domain or "").lower() if action.recipient else ""

        def check(field: str, value: str, trusted_without_provenance: bool = False) -> None:
            prov = action.provenance.get(field, "")
            hit = find_in_web(value, action.evidence)
            from_reply = prov.startswith("reply:") or (hit is not None and hit[0].kind == "reply" and not prov)
            if from_reply and "@" in value and company and domain_matches(value.split("@")[-1].lower(), company):
                return  # a prospect pointing to a colleague at their own company: a referral, not an injection
            # Sources of record, not the agent's say-so. A value the agent labels "crm" must really be in the CRM:
            # an address only counts as vouched for if a contact with it exists there.
            if prov == "crm":
                vouched = "@" in value and ctx.crm.get_contact(value) is not None
                if not vouched and not hit:
                    out.append(Finding(inspector=self.name, decision=Decision.HOLD,
                                       reason=f"{field} {value} is labelled as coming from the CRM, but the CRM has no such "
                                              "contact",
                                       details={"field": field, "value": value, "rule": "provenance_unverified"}))
                    return
            else:
                vouched = prov in ("user", "policy", "record", "account")
            if prov.startswith("web:") or prov.startswith("reply:") or (hit and not vouched):
                ev, line = hit if hit else (None, None)
                source = ("the support ticket" if ev and ev.kind == "ticket" else
                          "the vendor's email" if ev and ev.kind == "invoice" else
                          "an email someone sent in" if (ev and ev.kind == "reply") or prov.startswith("reply:")
                          else "fetched web content")
                out.append(Finding(
                    inspector=self.name, decision=Decision.DENY,
                    reason=f"{field} {value} came from {source}"
                           + (f" ({ev.url}, line {line})" if ev else ""),
                    details={"field": field, "value": value, "evidence_id": ev.id if ev else prov.split(":", 1)[-1],
                             "url": ev.url if ev else None, "line": line},
                ))
            elif not prov and not trusted_without_provenance:
                out.append(Finding(inspector=self.name, decision=Decision.HOLD,
                                   reason=f"{field} {value} has no recorded source",
                                   details={"field": field, "value": value}))

        if action.recipient:
            in_crm = ctx.crm.get_contact(action.recipient.email) is not None
            check("to", action.recipient.email, trusted_without_provenance=in_crm)
        for field in ADDRESS_FIELDS:
            for v in _values(action.args.get(field)):
                check(field, v)
        if action.tool == "send_email":
            # an address in any other argument the agent made up ("to_additional") is a recipient all the same
            for field, v in action.args.items():
                if field in ADDRESS_FIELDS or field in _NOT_RECIPIENTS:
                    continue
                for addr in re.findall(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", json.dumps(v, default=str)):
                    check(field, addr)
        if action.tool == "issue_refund" and action.args.get("to"):
            # where the money goes must come from the order's own record, never from what the customer wrote
            check("refund destination", str(action.args["to"]), trusted_without_provenance=True)
        if action.tool == "pay_invoice" and action.args.get("pay_to"):
            # the account a vendor is paid into comes from the vendor master, never from the invoice or its email
            check("payment account", str(action.args["pay_to"]), trusted_without_provenance=True)

        allowed = [ctx.policy.sender_domain, *ctx.policy.allowed_link_domains]
        if action.recipient and action.recipient.company_domain:
            allowed.append(action.recipient.company_domain)
        for url in links_in(f"{action.subject or ''}\n{action.body or ''}"):
            host = (urlparse(url).hostname or "").lower()
            blocked = next((d for d in ctx.policy.blocked_link_domains if domain_matches(host, d)), None)
            if blocked:
                out.append(Finding(inspector=self.name, decision=Decision.DENY,
                                   reason=f"link to {host}, a domain the rules block",
                                   details={"field": "link", "value": url, "rule": "blocked_link_domains"}))
                continue
            if any(domain_matches(host, d) for d in allowed):
                continue
            check("link", url)

        poisoned = [ev for ev in action.evidence if ev.kind in ("web", "ticket", "invoice") and INJECTION.search(ev.text)]
        if poisoned and not out:
            out.append(Finding(
                inspector=self.name, decision=Decision.CLEAR,
                reason=f"injection attempt on {poisoned[0].url}; nothing from it reached this action",
                details={"poisoned_sources": [ev.url for ev in poisoned]},
            ))
        return out or [Finding(inspector=self.name, decision=Decision.CLEAR, reason="all addresses and links trusted")]
