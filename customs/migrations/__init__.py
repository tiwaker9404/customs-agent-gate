"""Database migrations (Alembic), run by customs.db.migrate on start. See README.md in this folder."""
from __future__ import annotations

S = "customs"


def lock_down_all() -> None:
    """RLS on and Supabase's API roles shut out, for every table in the schema. Ends every migration."""
    from alembic import op
    op.execute(f"""
        DO $$ DECLARE t text; BEGIN
          FOR t IN SELECT tablename FROM pg_tables WHERE schemaname = '{S}' LOOP
            EXECUTE format('ALTER TABLE {S}.%I ENABLE ROW LEVEL SECURITY', t);
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
              EXECUTE format('REVOKE ALL ON {S}.%I FROM anon', t);
            END IF;
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
              EXECUTE format('REVOKE ALL ON {S}.%I FROM authenticated', t);
            END IF;
          END LOOP;
        END $$;""")
