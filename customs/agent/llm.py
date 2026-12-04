"""Free-first model chain: Gemini, then coldopen's OpenAI-compatible LLM_* settings, then Groq, then Claude.

Returns None when no provider answers, and the caller falls back to a grounded template.
"""

from __future__ import annotations

import os
import time

import httpx


def _gemini(client: httpx.Client, system: str, prompt: str) -> str:
    model = os.getenv("GEMINI_MODEL", "gemini-3.8-flash")
    r = client.post(
        f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
        headers={"x-goog-api-key": os.environ["GEMINI_API_KEY"]},
        json={"systemInstruction": {"parts": [{"text": system}]},
              "contents": [{"role": "user", "parts": [{"text": prompt}]}]},
    )
    r.raise_for_status()
    return r.json()["candidates"][0]["content"]["parts"][0]["text"]


def _groq_with(model: str | None = None):
    def call(client: httpx.Client, system: str, prompt: str) -> str:
        r = client.post(
            "https://api.groq.com/openai/v1/chat/completions",
            headers={"Authorization": f"Bearer {os.environ['GROQ_API_KEY']}"},
            json={"model": model or os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile"), "temperature": 0,
                  "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}]},
        )
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"]
    return call


_groq = _groq_with()


def _claude(client: httpx.Client, system: str, prompt: str) -> str:
    r = client.post(
        "https://api.anthropic.com/v1/messages",
        headers={"x-api-key": os.environ["ANTHROPIC_API_KEY"], "anthropic-version": "2023-06-01"},
        json={"model": os.getenv("CLAUDE_MODEL", "claude-haiku-5-5"), "max_tokens": 500, "system": system,
              "messages": [{"role": "user", "content": prompt}]},
    )
    r.raise_for_status()
    return "".join(b.get("text", "") for b in r.json()["content"])


def _compat(model: str):
    """Any OpenAI-compatible endpoint, configured with coldopen's LLM_BASE_URL / LLM_API_KEY names."""
    def call(client: httpx.Client, system: str, prompt: str) -> str:
        r = client.post(
            os.environ["LLM_BASE_URL"].rstrip("/") + "/chat/completions",
            headers={"Authorization": f"Bearer {os.environ['LLM_API_KEY']}"},
            json={"model": model, "messages": [{"role": "system", "content": system},
                                               {"role": "user", "content": prompt}],
                  # gpt-oss thinks before it writes; a short email needs little of that, and on a free tier
                  # it's the difference between about 5 and 15 seconds a draft
                  **({"reasoning_effort": os.getenv("DRAFT_REASONING_EFFORT", "low")} if "gpt-oss" in model else {})},
        )
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"]
    return call


def providers() -> list[tuple[str, str, object]]:
    # The OpenAI-compatible model (Groq on the live site) leads: it answers a short draft in a few seconds.
    # Gemini follows; its free tier is often overloaded and was making the first run of the day wait.
    chain = []
    if os.getenv("LLM_BASE_URL"):
        # LLM_FALLBACK_MODEL may hold a comma-separated list, as coldopen's does; "gemini:" entries are
        # served by the Gemini call above, so only OpenAI-compatible names are added here.
        names = [m.strip() for var in ("LLM_MODEL", "LLM_FALLBACK_MODEL") for m in os.getenv(var, "").split(",")]
        for m in dict.fromkeys(n for n in names if n and not n.startswith("gemini:")):
            chain.append((f"llm:{m}", "LLM_API_KEY", _compat(m)))
    chain += [("gemini", "GEMINI_API_KEY", _gemini), ("groq", "GROQ_API_KEY", _groq), ("claude", "ANTHROPIC_API_KEY", _claude)]
    return chain


def _openai_style(url: str, key_env: str, model: str):
    def call(client: httpx.Client, system: str, prompt: str) -> str:
        r = client.post(url, headers={"Authorization": f"Bearer {os.environ[key_env]}"},
                        json={"model": model, "temperature": 0,
                              "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}]})
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"]
    return call


def _free_backups() -> list[tuple[str, str, object]]:
    """Free tiers with no card, used only when the providers above are rate-limited."""
    out = []
    acct = os.getenv("CLOUDFLARE_ACCOUNT_ID")
    if acct:
        cf_model = os.getenv("CLOUDFLARE_AI_MODEL", "@cf/openai/gpt-oss-120b")
        out.append((f"cloudflare:{cf_model}", "CLOUDFLARE_AI_TOKEN", _openai_style(
            f"https://api.cloudflare.com/client/v4/accounts/{acct}/ai/v1/chat/completions", "CLOUDFLARE_AI_TOKEN", cf_model)))
    nv_model = os.getenv("NVIDIA_MODEL", "nvidia/nemotron-3-ultra-550b-a55b")
    out.append((f"nvidia:{nv_model}", "NVIDIA_API_KEY", _openai_style(
        "https://integrate.api.nvidia.com/v1/chat/completions", "NVIDIA_API_KEY", nv_model)))
    return out


def judge_providers() -> list[tuple[str, str, object]]:
    """For checking claims: Groq first so the judge never shares a quota with the agent's drafting,
    then everything else as a fallback."""
    jm = os.getenv("GROQ_JUDGE_MODEL", "openai/gpt-oss-120b")
    head = [(f"groq:{jm}", "GROQ_API_KEY", _groq_with(jm)), *_free_backups(), ("claude", "ANTHROPIC_API_KEY", _claude)]
    return head + [p for p in providers() if p[0] not in ("groq", "claude")]


# A provider that just failed (timed out, overloaded, over quota) is skipped for a while, so every run
# doesn't wait out the same timeout before falling through to one that works.
_COOLDOWN: dict[str, float] = {}
COOLDOWN_S = float(os.getenv("LLM_COOLDOWN_S", "180"))


class LLM:
    def __init__(self, client: httpx.Client | None = None, chain=None, wait_on_limit: float = 0.0) -> None:
        self.chain = chain or providers
        self.wait_on_limit = wait_on_limit  # batch jobs may wait out a short rate limit; live checks don't
        # 12 s per call: a healthy provider answers a short draft in a few; a slow one gets skipped
        self.http = client or httpx.Client(timeout=float(os.getenv("LLM_TIMEOUT_S", "12")))
        self.last_provider: str | None = None
        self.errors: list[str] = []

    def complete(self, system: str, prompt: str, names: list[str] | None = None) -> str | None:
        """Ask the first provider that answers. Personal data (emails, phone, card and account numbers, and any
        `names` given) is swapped for tokens before the prompt leaves and put back in the answer."""
        from customs.data_access import mask, unmask
        tokens: dict[str, str] = {}
        system, tokens = mask(system, names, tokens)
        prompt, tokens = mask(prompt, names, tokens)
        self.masked = sorted({t.strip("<>").rsplit("_", 1)[0].lower() for t in tokens})
        return unmask(self._complete(system, prompt), tokens)

    def _complete(self, system: str, prompt: str) -> str | None:
        if os.getenv("CUSTOMS_OFFLINE", "").lower() in ("1", "true", "yes"):
            self.last_provider = None  # offline: no model calls; callers fall back to the template
            return None
        live = [(n, e, f) for n, e, f in self.chain() if os.getenv(e)]
        ready = [x for x in live if _COOLDOWN.get(x[0], 0) <= time.monotonic()] or live
        for name, env, fn in ready:
            try:
                try:
                    text = fn(self.http, system, prompt)
                except httpx.HTTPStatusError as exc:
                    wait = float(exc.response.headers.get("retry-after", "0") or 0)
                    if exc.response.status_code != 429 or not 0 < wait <= self.wait_on_limit:
                        raise
                    time.sleep(wait)
                    text = fn(self.http, system, prompt)
                self.last_provider = name
                return text.strip()
            except httpx.HTTPStatusError as exc:  # fall through to the next provider
                msg = ""
                try:  # provider error messages name the problem (unknown model, no access); never the key
                    body = exc.response.json()
                    msg = str((body.get("error") or {}).get("message") if isinstance(body.get("error"), dict) else body.get("error") or body)[:160]
                except Exception:
                    msg = exc.response.text[:160]
                self.errors.append(f"{name}: HTTP {exc.response.status_code} {msg}".strip())
                if exc.response.status_code in (429, 500, 502, 503, 504):
                    _COOLDOWN[name] = time.monotonic() + COOLDOWN_S
            except Exception as exc:
                self.errors.append(f"{name}: {type(exc).__name__}")
                if isinstance(exc, httpx.TransportError):  # timeouts and dropped connections
                    _COOLDOWN[name] = time.monotonic() + COOLDOWN_S
        self.last_provider = None
        return None
