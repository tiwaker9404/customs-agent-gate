"""python -m customs.migrations new "message"  (autogenerate a revision against CUSTOMS_DATABASE_URL)
python -m customs.migrations upgrade         (apply pending revisions now)"""
import sys

from customs import db


def main() -> None:
    cmd = sys.argv[1] if len(sys.argv) > 1 else "upgrade"
    eng = db.make_engine(db.database_url(), run_migrations=False)
    if cmd == "new":
        from alembic import command
        with eng.begin() as c:
            cfg = db.alembic_config(c)
            command.revision(cfg, message=" ".join(sys.argv[2:]) or "change", autogenerate=True)
    else:
        db.migrate(eng)
        print("migrated to", db.schema_revision(eng))


if __name__ == "__main__":
    main()
