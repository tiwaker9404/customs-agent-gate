"""The one clock everything reads. In normal use it is the real time.

The sample-workspace builder sets it to a past moment so a simulated history carries the dates it
would have had; nothing in production sets it.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import date, datetime, timezone
from typing import Iterator

_fixed: datetime | None = None


def now() -> datetime:
    return _fixed or datetime.now(timezone.utc)


def today() -> date:
    return now().date()


@contextmanager
def at(t: datetime) -> Iterator[None]:
    global _fixed
    prev, _fixed = _fixed, t
    try:
        yield
    finally:
        _fixed = prev
