"""Second opinion for claims whose numbers and names all check out but whose wording drifts from the source.

The deterministic checks in `inspectors/claims.py` decide every claim that carries an invented number or
name. What they can't do is tell a paraphrase ("clearly resonating with over 3,500 brands") from a fabrication
that reuses the page's vocabulary. For those claims only, a model reads the claim against the closest source
sentences and answers SUPPORTED or NOT.

The judge can only clear a claim, never block one, and if it is slow, unconfigured or unsure the claim stays
flagged. Measured against hand-labeled drafts in `evals/real/`.
"""
from __future__ import annotations

import hashlib
import json
import re
import os
import threading
from collections import OrderedDict
from typing import Callable

import httpx

from customs.agent.llm import LLM, judge_providers

Judge = Callable[[str, list[str]], "bool | None"]

SYSTEM = (
    "You fact-check one sentence from a sales email against excerpts of the web pages its writer read.\n"
    "1. List every factual statement the sentence makes about the company: products, customers, partners, "
    "people, roles, places, numbers, dates, durations, funding, hiring, launches, results, and which of these "
    "belong together (whose result, which role is remote, what a number counts).\n"
    "2. Mark each one supported only if the excerpts state it or directly imply it. A number or detail attached "
    "to the wrong thing is NOT supported. A specific duration or streak ('third year running') is a fact.\n"
    "Not facts, so skip them: compliments and opinions (impressive, game-changer, clearly resonating), vague "
    "timing (recent, latest, just, new), the format something appeared in (press release, story, feature) when "
    "its content is on the page, anything the writer says about themselves, questions, greetings and wishes. "
    "A sentence with no facts in it is SUPPORTED.\n"
    'Reply with JSON only: {"facts": [{"fact": "...", "supported": true}], "verdict": "SUPPORTED" or "NOT"}. '
    "verdict is SUPPORTED only if every listed fact is supported."
)


class LLMJudge:
    def __init__(self, timeout_s: float = 4.0, cache_size: int = 2048, engine=None, wait_on_limit: float = 0.0) -> None:
        self.wait_on_limit = wait_on_limit
        self.engine = engine  # answers persist here, so reruns and demo replays don't call the model again
        self.http = httpx.Client(timeout=timeout_s)
        self.cache: OrderedDict[str, bool | None] = OrderedDict()
        self.size = cache_size
        self.lock = threading.Lock()
        self.calls = 0
        self.last: dict = {}

    def __call__(self, claim: str, sources: list[str], names: list[str] | None = None) -> bool | None:
        key = hashlib.sha256((claim + "\x00" + "\x00".join(sources)).encode()).hexdigest()
        with self.lock:
            if key in self.cache:
                return self.cache[key]
        stored = self._load(key)
        if stored is not None:
            with self.lock:
                self.cache[key] = stored
            return stored
        prompt = "Sources:\n" + "\n".join(f"- {s}" for s in sources) + f"\n\nSentence: {claim}"
        llm = LLM(self.http, chain=judge_providers, wait_on_limit=self.wait_on_limit)  # one per call: LLM keeps per-call state; the HTTP client is shared
        text = llm.complete(SYSTEM, prompt, names=names)
        verdict = _parse(text)
        self.last = {"provider": llm.last_provider, "raw": (text or "")[:600], "errors": llm.errors}
        with self.lock:
            self.calls += 1
            if verdict is not None:
                self.cache[key] = verdict
                if len(self.cache) > self.size:
                    self.cache.popitem(last=False)
        if verdict is not None:
            self._save(key, verdict, llm.last_provider, None)  # never store unmasked personal quotes in global cache
        return verdict

    def _load(self, key: str) -> bool | None:
        if self.engine is None:
            return None
        try:
            from sqlalchemy import select
            from customs.db import judgements
            with self.engine.connect() as c:
                row = c.execute(select(judgements.c.verdict).where(judgements.c.key == key)).first()
            return None if row is None else bool(row[0])
        except Exception:
            return None

    def _save(self, key: str, verdict: bool, model: str | None, raw: str | None) -> None:
        if self.engine is None:
            return
        try:
            from customs.db import judgements
            with self.engine.begin() as c:
                c.execute(judgements.insert().values(key=key, verdict=verdict, model=model, raw=(raw or "")[:2000]))
        except Exception:
            pass  # a duplicate from a parallel call, or the database is down: the in-memory answer stands


def _parse(text: str | None) -> bool | None:
    if not text:
        return None
    m = re.search(r"\{.*\}", text, re.S)
    if m:
        try:
            data = json.loads(m.group(0))
            facts = data.get("facts") or []
            if any(f.get("supported") is False for f in facts if isinstance(f, dict)):
                return False
            return str(data.get("verdict", "")).upper().startswith("SUPPORTED")
        except (ValueError, AttributeError):
            pass
    up = text.upper()
    if '"NOT"' in up or up.strip().startswith("NOT"):
        return False
    return None


def default_judge(engine=None) -> Judge | None:
    """A judge when a model is configured and CUSTOMS_CLAIM_JUDGE isn't 'off'."""
    if os.getenv("CUSTOMS_CLAIM_JUDGE", "on").lower() in ("off", "0", "false"):
        return None
    if os.getenv("CUSTOMS_OFFLINE", "").lower() in ("1", "true", "yes"):
        return None  # offline: the rules decide every claim
    if not any(os.getenv(k) for k in ("GEMINI_API_KEY", "LLM_API_KEY", "GROQ_API_KEY", "ANTHROPIC_API_KEY",
                                   "CLOUDFLARE_AI_TOKEN", "NVIDIA_API_KEY")):
        return None
    return LLMJudge(engine=engine)


_SHARED: list[Judge | None] = []


def shared_judge(engine=None) -> Judge | None:
    """One judge (and one cache) for the whole process."""
    if not _SHARED:
        _SHARED.append(default_judge(engine))
    return _SHARED[0]


def batch_judge(engine=None) -> Judge | None:
    """For evals: same model and stored answers, but waits out short rate limits instead of giving up."""
    j = default_judge(engine)
    if j is not None:
        j.wait_on_limit = 20.0
        j.http = httpx.Client(timeout=60)
    return j
