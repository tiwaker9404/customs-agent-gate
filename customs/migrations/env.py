"""Alembic environment: migrations run inside the app's own transaction (see customs.db.migrate)."""
from alembic import context
from sqlalchemy import text

from customs import db

if context.is_offline_mode():  # `upgrade --sql`: print the SQL instead of running it (for review or a dry run)
    context.configure(dialect_name="postgresql", target_metadata=db.metadata, version_table_schema=db.SCHEMA,
                      literal_binds=True, transactional_ddl=True)
    with context.begin_transaction():
        context.run_migrations()
else:
    connection = context.config.attributes["connection"]
    connection.execute(text(f"SET LOCAL search_path TO {db.SCHEMA}"))  # autogenerate compares against our schema
    context.configure(connection=connection, target_metadata=db.metadata, version_table_schema=db.SCHEMA,
                      transactional_ddl=True)
    with context.begin_transaction():
        context.run_migrations()
