"""${message}

Revision ID: ${up_revision}
"""
import sqlalchemy as sa
from alembic import op

from customs.migrations import lock_down_all

revision = ${repr(up_revision)}
down_revision = ${repr(down_revision)}
branch_labels = None
depends_on = None

S = "customs"  # every table lives in this schema; pass schema=S to each op


def upgrade() -> None:
    ${upgrades if upgrades else "pass"}
    lock_down_all()  # any new table: RLS on, Supabase's API roles shut out


def downgrade() -> None:
    ${downgrades if downgrades else "pass"}
