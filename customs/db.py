"""One storage layer for every tenant: SQLite locally and in tests, Postgres (Supabase) in production.

All tables live in the `customs` schema on Postgres, so they can share a database with other apps
without touching them. Every row carries a tenant (workspace) id.
"""

from __future__ import annotations

import contextlib
import logging
import os
import tempfile

from sqlalchemy import (
    Float,
    Boolean,
    Column, DateTime, Integer, MetaData, String, Table, Text, create_engine, func, text,
)
from sqlalchemy.engine import Engine
from sqlalchemy.pool import NullPool

SCHEMA = os.getenv("CUSTOMS_DB_SCHEMA", "customs")  # Postgres schema; one per deployment
metadata = MetaData()

T = lambda name, *cols: Table(name, metadata, Column("tenant", String(64), primary_key=True), *cols)  # noqa: E731

audit = T("audit", Column("seq", Integer, primary_key=True, autoincrement=False), Column("action_id", String(96)),
          Column("decision", String(32)), Column("payload", Text), Column("prev_hash", String(64)),
          Column("hash", String(64)))
vault = T("vault", Column("subject_id", String(40), primary_key=True), Column("action_id", String(96), primary_key=True),
          Column("payload", Text))
evidence = T("evidence", Column("run_id", String(40), primary_key=True), Column("id", String(64), primary_key=True),
             Column("json", Text))
outbox = T("outbox", Column("seq", Integer, primary_key=True, autoincrement=False), Column("run_id", String(40)),
           Column("action_id", String(96)), Column("tool", String(40)), Column("json", Text),
           Column("created_at", DateTime(timezone=True), server_default=func.now()))
contacts = T("contacts", Column("email", String(320), primary_key=True), Column("json", Text))
sends = T("sends", Column("agent_id", String(64), primary_key=True), Column("day", String(10), primary_key=True),
          Column("count", Integer, nullable=False))
erased = T("erased", Column("subject_id", String(40), primary_key=True))
holds = T("holds", Column("action_id", String(96), primary_key=True), Column("action", Text), Column("verdict", Text),
          Column("created_at", DateTime(timezone=True), server_default=func.now()))
eval_cases = T("eval_cases", Column("action_id", String(96), primary_key=True), Column("json", Text),
               Column("created_at", DateTime(timezone=True), server_default=func.now()))
policies = Table("policies", metadata, Column("tenant", String(64), primary_key=True), Column("yaml", Text),
                 Column("updated_at", DateTime(timezone=True), server_default=func.now()))
workspaces = Table("workspaces", metadata, Column("id", String(64), primary_key=True), Column("name", String(120)),
                   Column("kind", String(16)), Column("created_at", DateTime(timezone=True), server_default=func.now()))


policy_versions = Table("policy_versions", metadata, Column("tenant", String(64), primary_key=True),
                        Column("version", Integer, primary_key=True, autoincrement=False), Column("yaml", Text),
                        Column("author", String(120)), Column("note", Text), Column("impact", Text),
                        Column("created_at", DateTime(timezone=True), server_default=func.now()))
settings = Table("settings", metadata, Column("tenant", String(64), primary_key=True), Column("json", Text),
                 Column("updated_at", DateTime(timezone=True), server_default=func.now(), onupdate=func.now()))
api_keys = Table("api_keys", metadata, Column("key_hash", String(64), primary_key=True),
                 Column("workspace", String(64), index=True), Column("name", String(120)), Column("prefix", String(16)),
                 Column("created_at", DateTime(timezone=True), server_default=func.now()),
                 Column("last_used_at", DateTime(timezone=True)))
# A ruling per idempotency key, so an agent that crashes and retries gets the same ruling back, and an
# action that already ran is not run again, even after Customs itself restarts.
rulings = T("rulings", Column("key", String(200), primary_key=True), Column("action_id", String(40), index=True),
            Column("verdict", Text), Column("ran", Boolean, default=False),
            Column("created_at", DateTime(timezone=True), server_default=func.now()))
# The store's money and account ledger for the support agent: refunds issued and account changes applied.
payments = T("payments", Column("id", String(40), primary_key=True), Column("kind", String(24)),
             Column("order_id", String(40), index=True), Column("customer", String(320), index=True),
             Column("amount", Float), Column("destination", String(120)), Column("action_id", String(40), index=True),
             Column("json", Text), Column("created_at", DateTime(timezone=True), server_default=func.now()))
# Requests people make about their own data: access, erasure, opt-out, correction, with their legal deadline.
privacy_requests = T("privacy_requests", Column("id", String(40), primary_key=True), Column("email", String(320), index=True),
                     Column("kind", String(16)), Column("status", String(32)), Column("json", Text),
                     Column("created_at", DateTime(timezone=True), server_default=func.now(), index=True))
# Any system of record Customs guards writes to, as rows keyed by table and key (the demo warehouse lives here).
records = T("records", Column("tbl", String(64), primary_key=True), Column("key", String(120), primary_key=True),
            Column("json", Text), Column("version", Integer), Column("action_id", String(40)),
            Column("updated_at", DateTime(timezone=True), server_default=func.now()))
# What each reversible write changed: the record before and after, so it can be rolled back safely.
undo = T("undo", Column("action_id", String(40), primary_key=True), Column("tool", String(40)), Column("target", Text),
         Column("before", Text), Column("after", Text), Column("undone_by", String(40)),
         Column("created_at", DateTime(timezone=True), server_default=func.now()))
# Every read of a person's data through Customs: under their one-way fingerprint, never their address.
members = T("members", Column("email", String(254), primary_key=True), Column("role", String(16)),
            Column("added_by", String(254)), Column("created_at", DateTime(timezone=True), server_default=func.now()))
data_access = T("data_access", Column("id", String(40), primary_key=True), Column("subject", String(80), index=True),
                Column("json", Text), Column("created_at", DateTime(timezone=True), server_default=func.now()))
runs = T("runs", Column("run_id", String(40), primary_key=True), Column("json", Text),
         Column("decision", String(16)), Column("readback_failed", Boolean),
         Column("created_at", DateTime(timezone=True), server_default=func.now(), index=True))
# Counters for each agent run (Rule of Two flags, action count, money moved), so a restart or a second instance
# sees the same run. Counts and flags only, never content. The row is locked while one action of the run is ruled.
run_sessions = T("run_sessions", Column("run_id", String(96), primary_key=True),
                 Column("untrusted", Boolean, nullable=False, default=False),
                 Column("personal", Boolean, nullable=False, default=False),
                 Column("actions", Integer, nullable=False, default=0), Column("money", Float, nullable=False, default=0.0),
                 Column("updated_at", DateTime(timezone=True), server_default=func.now(), index=True))
# One row per charged agent run, for the sliding one-hour run limits. The visitor is a keyed fingerprint of the
# address, never the address itself; rows older than an hour are deleted as new ones arrive.
run_charges = T("run_charges", Column("id", String(32), primary_key=True), Column("visitor", String(40), index=True),
                Column("at", Float, nullable=False, index=True))
# A number per workspace that goes up whenever its rules or set-up change. Each instance keeps a compiled copy
# of a workspace in memory and checks this number before using it, so a change made on one instance reaches all.
workspace_gen = T("workspace_gen", Column("gen", Integer, nullable=False, default=0))
judgements = Table("judgements", metadata, Column("key", String(64), primary_key=True), Column("verdict", Boolean),
                   Column("model", String(80)), Column("raw", Text),
                   Column("created_at", DateTime(timezone=True), server_default=func.now()))


def database_url() -> str | None:
    """First configured Postgres URL. Accepts a few names so existing settings work as they are."""
    for var in ("CUSTOMS_DATABASE_URL", "SUPABASE_DB_URL", "SUPABASE_DATABASE_URL", "SUPABASE_URL", "DATABASE_URL"):
        v = os.getenv(var, "")
        if v.startswith(("postgres://", "postgresql://", "postgresql+psycopg://")):
            return v
    return None


def make_engine(url: str | None = None, run_migrations: bool = True) -> Engine:
    url = url if url is not None else database_url()
    if not url or url.startswith("sqlite"):
        if not url or url in ("sqlite://", "sqlite:///:memory:"):
            # A private temp file instead of shared memory: inspectors run in parallel threads,
            # and a fresh connection per use on a file is thread-safe.
            fd, path = tempfile.mkstemp(prefix="customs-", suffix=".db")
            os.close(fd)
            url = f"sqlite:///{path}"
        eng = create_engine(url, poolclass=NullPool, connect_args={"check_same_thread": False, "timeout": 30})
        metadata.create_all(eng)
        return eng
    url = url.replace("postgres://", "postgresql+psycopg://", 1).replace("postgresql://", "postgresql+psycopg://", 1)
    eng = create_engine(
        # No ping before every use (one round trip each time): connections are replaced after two minutes and
        # kept alive by TCP keepalives instead, and a dropped one is discarded by the pool on its first error.
        url, pool_pre_ping=False, pool_recycle=120, pool_size=5, max_overflow=10,
        connect_args={"prepare_threshold": None,  # safe behind Supabase's pooler
                      "keepalives": 1, "keepalives_idle": 30, "keepalives_interval": 10, "keepalives_count": 3},
        execution_options={"schema_translate_map": {None: SCHEMA}},
    )
    with eng.begin() as c:
        c.execute(text(f"CREATE SCHEMA IF NOT EXISTS {SCHEMA}"))
    eng = _autocommit_reads(eng)
    if run_migrations:  # the schema comes from customs/migrations, not create_all, on Postgres
        migrate(eng)
    return eng


MIGRATIONS = os.path.join(os.path.dirname(__file__), "migrations")


def alembic_config(conn):
    from alembic.config import Config
    cfg = Config()
    cfg.set_main_option("script_location", MIGRATIONS)
    cfg.attributes["connection"] = conn
    return cfg


class MigrationError(RuntimeError):
    """The database was reached but its schema could not be brought up to date: never fall back to SQLite."""


def migrate(engine: Engine) -> None:
    """Bring a Postgres schema up to the newest migration. Two instances starting together take turns."""
    from alembic import command
    try:
        with engine.begin() as c:
            c.execute(text("SELECT pg_advisory_xact_lock(hashtext('customs:migrate'))"))
            command.upgrade(alembic_config(c), "head")
    except Exception as exc:
        raise MigrationError(f"migration failed: {exc}") from exc


def schema_revision(engine: Engine) -> str | None:
    """The migration the database is at (None before the first)."""
    with engine.connect() as c:
        return c.execute(text(f"SELECT to_regclass('{SCHEMA}.alembic_version') IS NOT NULL")).scalar() and \
            c.execute(text(f"SELECT version_num FROM {SCHEMA}.alembic_version")).scalar()


def _autocommit_reads(eng: Engine) -> Engine:
    """`engine.connect()` gives an autocommit connection, so a read is one round trip (no BEGIN, no ROLLBACK);
    `engine.begin()` still opens a real transaction for writes that must land together."""
    plain = eng.connect
    auto = eng.execution_options(isolation_level="AUTOCOMMIT")

    @contextlib.contextmanager
    def begin():
        with plain() as conn, conn.begin():
            yield conn

    eng.connect = auto.connect  # type: ignore[method-assign]
    eng.begin = begin  # type: ignore[method-assign]
    return eng


STATUS = {"storage": "sqlite", "fallback_reason": None}


def make_engine_safe() -> Engine:
    """Production entry point: use Postgres when configured, but never crash the service over it."""
    url = database_url()
    if not url:
        STATUS.update(storage="sqlite", fallback_reason="no database URL configured")
        return make_engine("sqlite:///customs_local.db")
    try:
        eng = make_engine(url)
        STATUS.update(storage="postgresql", fallback_reason=None)
        return eng
    except MigrationError:  # a half-migrated database must stop the deploy, not run on a local file
        raise
    except Exception as exc:  # bad password, paused project, network
        msg = str(exc).splitlines()[0][:200]
        user = url.split("://", 1)[-1].split(":", 1)[0]
        STATUS.update(storage="sqlite", fallback_reason=f"database unreachable as user '{user}': {msg}")
        logging.getLogger("customs.db").error("database unavailable, using local SQLite: %s", msg)
        return make_engine("sqlite:///customs_local.db")


def is_postgres(engine: Engine) -> bool:
    return engine.dialect.name == "postgresql"


def bump_generation(conn, tenant: str) -> None:
    """Mark a workspace's cached copies stale on every instance (call inside the transaction that changes it)."""
    from sqlalchemy.dialects import postgresql, sqlite
    t = workspace_gen
    ins = (postgresql.insert if conn.dialect.name == "postgresql" else sqlite.insert)(t)
    conn.execute(ins.values(tenant=tenant, gen=1)
                 .on_conflict_do_update(index_elements=[t.c.tenant], set_={"gen": t.c.gen + 1}))


def generation(conn, tenant: str) -> int:
    row = conn.execute(workspace_gen.select().with_only_columns(workspace_gen.c.gen)
                       .where(workspace_gen.c.tenant == tenant)).first()
    return row[0] if row else 0
