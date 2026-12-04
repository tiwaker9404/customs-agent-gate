"""The migrations build exactly the schema customs/db.py describes, and leave every table locked down.

Runs when CUSTOMS_TEST_DATABASE_URL points at a Postgres (CI starts one); each test gets its own database.
"""
from __future__ import annotations

import os
import uuid

import pytest
from sqlalchemy import create_engine, inspect, text

from customs import db

URL = os.getenv("CUSTOMS_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="needs CUSTOMS_TEST_DATABASE_URL (a Postgres)")


@pytest.fixture
def fresh_db():
    """An empty database with Supabase's two API roles, like a new Supabase project."""
    admin = create_engine(URL.replace("postgresql://", "postgresql+psycopg://", 1), isolation_level="AUTOCOMMIT")
    name = "mig_" + uuid.uuid4().hex[:10]
    with admin.connect() as c:
        c.execute(text(f"CREATE DATABASE {name}"))
        for role in ("anon", "authenticated"):
            c.execute(text(f"DO $$ BEGIN CREATE ROLE {role} NOLOGIN; EXCEPTION WHEN duplicate_object THEN NULL; END $$"))
    url = URL.rsplit("/", 1)[0] + "/" + name
    yield url
    with admin.connect() as c:
        c.execute(text(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)"))
    admin.dispose()


def _shape(engine) -> dict:
    """Tables, columns (type, nullable), primary keys and indexes in the customs schema."""
    ins = inspect(engine)
    out = {}
    for t in ins.get_table_names(schema=db.SCHEMA):
        if t == "alembic_version":
            continue
        cols = {c["name"]: (str(c["type"]), c["nullable"]) for c in ins.get_columns(t, schema=db.SCHEMA)}
        pk = tuple(ins.get_pk_constraint(t, schema=db.SCHEMA)["constrained_columns"])
        idx = sorted((i["name"], tuple(i["column_names"])) for i in ins.get_indexes(t, schema=db.SCHEMA))
        out[t] = (cols, pk, idx)
    return out


def _create_all_shape(url: str) -> dict:
    """What the code describes: metadata.create_all into the schema, the way the app used to build it."""
    eng = db.make_engine(url, run_migrations=False)
    db.metadata.create_all(eng)
    shape = _shape(eng)
    eng.dispose()
    return shape


def _locked_down(engine) -> list[str]:
    """Tables in the schema that are open: RLS off, or readable by anon or authenticated."""
    with engine.connect() as c:
        rows = c.execute(text(f"""
            SELECT c.relname, c.relrowsecurity,
                   has_table_privilege('anon', c.oid, 'SELECT'), has_table_privilege('authenticated', c.oid, 'SELECT')
            FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = '{db.SCHEMA}' AND c.relkind = 'r'""")).all()
    return [r[0] for r in rows if not r[1] or r[2] or r[3]]


def test_migrations_build_exactly_what_the_code_describes(fresh_db, tmp_path):
    migrated = db.make_engine(fresh_db)
    assert db.schema_revision(migrated) is not None
    got = _shape(migrated)
    migrated.dispose()
    with create_engine(fresh_db.replace("postgresql://", "postgresql+psycopg://", 1)).begin() as c:
        c.execute(text(f"DROP SCHEMA {db.SCHEMA} CASCADE"))
    want = _create_all_shape(fresh_db)
    assert set(got) == set(want), "a table in customs/db.py has no migration (or the reverse)"
    for t in want:
        assert got[t] == want[t], f"{t} differs between the migrations and customs/db.py"


def test_every_table_is_locked_down_and_a_second_start_changes_nothing(fresh_db):
    eng = db.make_engine(fresh_db)
    assert _locked_down(eng) == []
    before = _shape(eng)
    again = db.make_engine(fresh_db)  # a second instance starting: nothing to do
    assert _shape(again) == before and db.schema_revision(again) == db.schema_revision(eng)

