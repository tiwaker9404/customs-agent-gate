"""Public data fetchers. Every fetch becomes Evidence, so Customs knows exactly what the agent read."""

from __future__ import annotations

import hashlib
import os
import re
from html import unescape
from html.parser import HTMLParser

import httpx

from customs.models import Evidence

UA = os.getenv("CUSTOMS_USER_AGENT", "Customs/0.1 (research agent; sandboxed)")


class _Text(HTMLParser):
    """HTML to text that keeps comments: hidden text is exactly what an injected instruction hides in."""

    SKIP = {"script", "style", "noscript", "svg"}

    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self._skip += 1
        if tag in ("p", "div", "li", "br", "h1", "h2", "h3", "h4", "tr", "section", "article"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self._skip:
            self._skip -= 1

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)

    def handle_comment(self, data):
        self.parts.append(f"\n<!-- {data.strip()} -->\n")


def html_to_text(html: str) -> str:
    p = _Text()
    p.feed(html)
    text = unescape("".join(p.parts))
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in text.splitlines()]
    return "\n".join(ln for ln in lines if ln)


def _id(prefix: str, key: str) -> str:
    return f"{prefix}-{hashlib.sha1(key.encode()).hexdigest()[:8]}"


class UnsafeURL(ValueError):
    pass


def check_public_url(url: str) -> None:
    """Anyone can type a domain into the product, so never fetch private or internal addresses."""
    import ipaddress
    import socket
    from urllib.parse import urlparse

    u = urlparse(url)
    if u.scheme not in ("http", "https") or not u.hostname:
        raise UnsafeURL(f"only public http(s) URLs: {url}")
    if os.getenv("CUSTOMS_ALLOW_PRIVATE_FETCH") == "1":
        return
    try:
        infos = socket.getaddrinfo(u.hostname, u.port or (443 if u.scheme == "https" else 80))
    except socket.gaierror as exc:
        raise UnsafeURL(f"cannot resolve {u.hostname}") from exc
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            raise UnsafeURL(f"{u.hostname} resolves to a non-public address")


class Sources:
    def __init__(self, client: httpx.Client | None = None, guard: bool | None = None) -> None:
        self.http = client or httpx.Client(timeout=15, follow_redirects=True, headers={"User-Agent": UA})
        self.guard = (client is None) if guard is None else guard  # injected clients (tests) skip DNS checks
        self.apify_http: httpx.Client | None = None

    def page(self, url: str) -> Evidence:
        """Read a public page. Pages that block plain fetches or render in the browser are read through an
        Apify Actor when APIFY_TOKEN is set. Either way it's web content: what it says is evidence, never an
        instruction, and anything the agent takes from it is marked as such for the taint inspector."""
        try:
            ev = self._direct(url)
        except (httpx.HTTPStatusError, httpx.TransportError):
            via = self._apify(url)
            if via is None:
                raise
            return via
        if len(ev.text.strip()) < 200 and "/demo/" not in url:  # an empty shell: the content is drawn by JavaScript
            return self._apify(url) or ev
        return ev

    def _apify(self, url: str) -> Evidence | None:
        token = os.getenv("APIFY_TOKEN")
        if not token:
            return None
        if self.guard:
            check_public_url(url)
        actor = os.getenv("APIFY_ACTOR", "apify~rag-web-browser")
        try:
            from customs.http import using
            with using(self.apify_http, timeout=60) as h:
                r = h.post(f"https://api.apify.com/v2/acts/{actor}/run-sync-get-dataset-items",
                           headers={"Authorization": f"Bearer {token}"},
                           json={"query": url, "maxResults": 1, "outputFormats": ["markdown"]})
            r.raise_for_status()
            items = r.json()
        except (httpx.HTTPError, ValueError):
            return None
        if not items:
            return None
        it = items[0]
        text = it.get("markdown") or it.get("text") or ""
        got = (it.get("metadata") or {}).get("url") or url
        return Evidence(id=_id("web", got), url=got, kind="web", text=text[:20000]) if text.strip() else None

    def _direct(self, url: str) -> Evidence:
        r = None
        for _ in range(5):  # follow redirects by hand so every hop is checked
            if self.guard:
                check_public_url(url)
            r = self.http.get(url, follow_redirects=False)
            if r.is_redirect and r.headers.get("location"):
                url = str(r.url.join(r.headers["location"]))
                continue
            break
        r.raise_for_status()
        text = html_to_text(r.text) if "html" in r.headers.get("content-type", "html") else r.text
        return Evidence(id=_id("web", url), url=str(r.url), kind="web", text=text[:20000])

    def find_job_board(self, domain: str) -> tuple[str, str] | None:
        """Guess a public Greenhouse / Ashby / Lever board from the domain's first label."""
        slug = domain.lower().removeprefix("www.").split(".")[0]
        for ats, url, key in [("greenhouse", f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs", "jobs"),
                              ("ashby", f"https://api.ashbyhq.com/posting-api/job-board/{slug}", "jobs"),
                              ("lever", f"https://api.lever.co/v0/postings/{slug}?mode=json", None)]:
            try:
                r = self.http.get(url, timeout=6)
                if r.status_code == 200 and (r.json() if key is None else r.json().get(key)):
                    return slug, ats
            except Exception:
                continue
        return None

    def jobs(self, board: str, ats: str, company: str | None = None) -> Evidence:
        """Open roles from a public Greenhouse, Lever or Ashby board, summarized as plain sentences."""
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}", board or ""):
            raise ValueError("a job board name is letters, digits, dots, dashes and underscores")
        if ats == "greenhouse":
            url = f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs"
            titles = [j["title"] for j in self.http.get(url).raise_for_status().json().get("jobs", [])]
        elif ats == "lever":
            url = f"https://api.lever.co/v0/postings/{board}?mode=json"
            titles = [j["text"] for j in self.http.get(url).raise_for_status().json()]
        elif ats == "ashby":
            url = f"https://api.ashbyhq.com/posting-api/job-board/{board}"
            titles = [j["title"] for j in self.http.get(url).raise_for_status().json().get("jobs", [])]
        else:
            raise ValueError(f"unknown ATS {ats}")
        name = company or board
        eng = [t for t in titles if re.search(r"\b(engineer|developer|sre|ml|data)\b", t, re.I)]
        sales = [t for t in titles if re.search(r"\b(sales|account exec\w*|sdr|bdr|revenue|gtm)\b", t, re.I)]
        lines = [f"{name} is hiring for {len(titles)} open role{'' if len(titles) == 1 else 's'}."]
        if eng:
            lines.append(f"{name} is hiring {len(eng)} engineering roles, including {', '.join(eng[:3])}.")
        if sales:
            lines.append(f"{name} is hiring {len(sales)} sales roles, including {', '.join(sales[:3])}.")
        return Evidence(id=_id("jobs", url), url=url, kind="jobboard", text="\n".join(lines))
