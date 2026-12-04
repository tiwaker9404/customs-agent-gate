"""The one-round-trip audit append on real Postgres: concurrent writers in separate processes never fork the chain.

Runs when CUSTOMS_TEST_DATABASE_URL points at a Postgres (CI starts one); skipped otherwise.
"""
import multiprocessing as mp
import os

import pytest

URL = os.getenv("CUSTOMS_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="needs CUSTOMS_TEST_DATABASE_URL (a Postgres)")


def _writer(n: int, tenant: str) -> None:
    from customs import db
    from customs.audit import AuditLog
    log = AuditLog(db.make_engine(URL), tenant)
    for i in range(n):
        log.append(f"a{i}", "clear", {"i": i, "by": mp.current_process().name})


def test_parallel_processes_keep_one_unbroken_chain():
    from sqlalchemy import text

    from customs import db
    from customs.audit import AuditLog, _digest, GENESIS
    eng = db.make_engine(URL)
    tenant = f"pgtest-{os.getpid()}"
    ps = [mp.get_context("spawn").Process(target=_writer, args=(25, tenant)) for _ in range(4)]
    [p.start() for p in ps]
    [p.join() for p in ps]
    log = AuditLog(eng, tenant)
    assert log.count() == 100 and log.verify() == (True, None)
    first = log.entries(limit=200)[-1]
    assert first["seq"] == 1 and first["hash"] == _digest(GENESIS, __import__("json").dumps(first["record"], sort_keys=True))
    with eng.begin() as c:
        c.execute(text("UPDATE customs.audit SET payload = payload || ' ' WHERE tenant = :t AND seq = 7"), {"t": tenant})
    assert log.verify()[0] is False  # an edit still breaks it
