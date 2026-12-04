"""Juniper Goods' marketing records (fictional): the fact sheet a post's claims are checked against, what's
internal or embargoed, and the releases that say who may be named or quoted, where, and in what words."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import yaml

DATA_FILE = Path(__file__).resolve().parent.parent / "prospects" / "content.yaml"


@lru_cache(maxsize=1)
def data() -> dict:
    return yaml.safe_load(DATA_FILE.read_text())


def briefs() -> dict[str, dict]:
    return {b["id"]: b for b in data()["briefs"]}


def people() -> list[dict]:
    """Every person the company knows by name: customers from the store, and anyone with a release."""
    from customs.support import data as store
    out = {c["email"]: {"email": c["email"], "name": c["name"], "source": "a customer of the store"}
           for c in store()["customers"]}
    for r in data()["releases"]:
        if r.get("person"):
            out.setdefault(r["person"], {"email": r["person"], "name": r["name"], "source": None})
    return list(out.values())
