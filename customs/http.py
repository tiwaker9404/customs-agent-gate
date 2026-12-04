"""One-shot HTTP calls that close their connection afterwards (an injected client is left open for its owner)."""
from __future__ import annotations

from contextlib import contextmanager

import httpx


@contextmanager
def using(client: httpx.Client | None, **kw):
    if client is not None:
        yield client
        return
    with httpx.Client(**kw) as own:
        yield own
