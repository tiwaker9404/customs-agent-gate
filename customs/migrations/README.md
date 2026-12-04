# Migrations

Postgres only (SQLite, used locally and in tests, is built straight from `customs/db.py`).
The app runs `alembic upgrade head` on start, under an advisory lock, so two instances never migrate at once.

To change the schema: edit `customs/db.py`, then add a revision:

    python -m customs.migrations new "add widgets table"   # autogenerates against CUSTOMS_DATABASE_URL

Pass `schema=S` to every op and keep the `lock_down_all()` call at the end of `upgrade()`, so every table keeps
RLS on with `anon` and `authenticated` revoked. `tests/test_migrations.py` fails if the migrations and
`customs/db.py` disagree, or if any table in the schema is left open.
