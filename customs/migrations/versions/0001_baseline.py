"""Baseline: every table Customs had on Dec 1, 2026, as Supabase already holds them.

Safe on a database that already has these tables (production): each table and index is created only if missing,
indexes made by hand under an older name are renamed rather than duplicated, and RLS is switched on for every
table in the schema with anon and authenticated revoked (Supabase's API roles; skipped where they don't exist).

Revision ID: 0001
"""
import sqlalchemy as sa
from alembic import op

from customs.migrations import lock_down_all

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

from customs.db import SCHEMA as S  # noqa: E402
# Indexes first made by hand in Supabase with a customs_ prefix; the code names them without it.
RENAMED = {
    "ix_customs_api_keys_workspace": "ix_api_keys_workspace",
    "ix_customs_rulings_action_id": "ix_rulings_action_id",
    "ix_customs_run_charges_at": "ix_run_charges_at",
    "ix_customs_run_charges_visitor": "ix_run_charges_visitor",
    "ix_customs_run_sessions_updated_at": "ix_run_sessions_updated_at",
}


def upgrade() -> None:
    for old, new in RENAMED.items():
        op.execute(f"""
            DO $$ BEGIN
              IF to_regclass('{S}.{old}') IS NOT NULL AND to_regclass('{S}.{new}') IS NULL THEN
                ALTER INDEX {S}.{old} RENAME TO {new};
              END IF;
            END $$;""")
    op.create_table('api_keys',
    sa.Column('key_hash', sa.String(length=64), nullable=False),
    sa.Column('workspace', sa.String(length=64), nullable=True),
    sa.Column('name', sa.String(length=120), nullable=True),
    sa.Column('prefix', sa.String(length=16), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=True),
    sa.Column('last_used_at', sa.DateTime(timezone=True), nullable=True),
    sa.PrimaryKeyConstraint('key_hash'),
    schema=S, if_not_exists=True,
    )
    op.create_index(op.f('ix_api_keys_workspace'), 'api_keys', ['workspace'], unique=False, schema=S, if_not_exists=True)
    op.create_table('audit',
    sa.Column('tenant', sa.String(length=64), nullable=False),
    sa.Column('seq', sa.Integer(), autoincrement=False, nullable=False),
    sa.Column('action_id', sa.String(length=96), nullable=True),
    sa.Column('decision', sa.String(length=32), nullable=True),
    sa.Column('payload', sa.Text(), nullable=True),
    sa.Column('prev_hash', sa.String(length=64), nullable=True),
    sa.Column('hash', sa.String(length=64), nullable=True),
    sa.PrimaryKeyConstraint('tenant', 'seq'),
    schema=S, if_not_exists=True,
    )
    op.create_table('contacts',
    sa.Column('tenant', sa.String(length=64), nullable=False),
    sa.Column('email', sa.String(length=320), nullable=False),
    sa.Column('json', sa.Text(), nullable=True),
    sa.PrimaryKeyConstraint('tenant', 'email'),
    schema=S, if_not_exists=True,
    )
    op.create_table('data_access',
    sa.Column('tenant', sa.String(length=64), nullable=False),
    sa.Column('id', sa.String(length=40), nullable=False),
    sa.Column('subject', sa.String(length=80), nullable=True),
    sa.Column('json', sa.Text(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=True),
    sa.PrimaryKeyConstraint('tenant', 'id'),
    schema=S, if_not_exists=True,
    )
    op.create_index(op.f('ix_data_access_subject'), 'data_access', ['subject'], unique=False, schema=S, if_not_exists=True)
    op.create_table('erased',
    sa.Column('tenant', sa.String(length=64), nullable=False),
    sa.Column('subject_id', sa.String(length=40), nullable=False),
    sa.PrimaryKeyConstraint('tenant', 'subject_id'),
    schema=S, if_not_exists=True,
    )
    op.create_table('eval_cases',
    sa.Column('tenant', sa.String(length=64), nullable=False),
    sa.Column('action_id', sa.String(length=96), nullable=False),
    sa.Column('json', sa.Text(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=True),
    sa.PrimaryKeyConstraint('tenant', 'action_id'),
    schema=S, if_not_exists=True,
    )
    op.create_table('evidence',
    sa.Column('tenant', sa.String(length=64), nullable=False),
    sa.Column('run_id', sa.String(length=40), nullable=False),
    sa.Column('id', sa.String(length=64), nullable=False),
    sa.Column('json', sa.Text(), nullable=True),
    sa.PrimaryKeyConstraint('tenant', 'run_id', 'id'),
    schema=S, if_not_exists=True,
    )
    op.create_table('holds',
    sa.Column('tenant', sa.String(length=64), nullable=False),
    sa.Column('action_id', sa.String(length=96), nullable=False),
    sa.Column('action', sa.Text(), nullable=True),
    sa.Column('verdict', sa.Text(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=True),
    sa.PrimaryKeyConstraint('tenant', 'action_id'),
    schema=S, if_not_exists=True,
    )
    op.create_table('judgements',
    sa.Column('key', sa.String(length=64), nullable=False),
    sa.Column('verdict', sa.Boolean(), nullable=True),
    sa.Column('model', sa.String(length=80), nullable=True),
    sa.Column('raw', sa.Text(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=True),
    sa.PrimaryKeyConstraint('key'),
    schema=S, if_not_exists=True,
    )
    op.create_table('members',
    sa.Column('tenant', sa.String(length=64), nullable=False),
    sa.Column('email', sa.String(length=254), nullable=False),
    sa.Column('role', sa.String(length=16), nullable=True),
    sa.Column('added_by', sa.String(length=254), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=True),
    sa.PrimaryKeyConstraint('tenant', 'email'),
    schema=S, if_not_exists=True,
    )
    op.create_table('outbox',
    sa.Column('tenant', sa.String(length=64), nullable=False),
    sa.Column('seq', sa.Integer(), autoincrement=False, nullable=False),
    sa.Column('run_id', sa.String(length=40), nullable=True),
    sa.Column('action_id', sa.String(length=96), nullable=True),
    sa.Column('tool', sa.String(length=40), nullable=True),
    sa.Column('json', sa.Text(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=True),
    sa.PrimaryKeyConstraint('tenant', 'seq'),
    schema=S, if_not_exists=True,
    )
    op.create_table('payments',
    sa.Column('tenant', sa.String(length=64), nullable=False),
    sa.Column('id', sa.String(length=40), nullable=False),
    sa.Column('kind', sa.String(length=24), nullable=True),
    sa.Column('order_id', sa.String(length=40), nullable=True),
    sa.Column('customer', sa.String(length=320), nullable=True),
    sa.Column('amount', sa.Float(), nullable=True),
    sa.Column('destination', sa.String(length=120), nullable=True),
    sa.Column('action_id', sa.String(length=40), nullable=True),
    sa.Column('json', sa.Text(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=True),
    sa.PrimaryKeyConstraint('tenant', 'id'),
    schema=S, if_not_exists=True,
    )
    op.create_index(op.f('ix_payments_action_id'), 'payments', ['action_id'], unique=False, schema=S, if_not_exists=True)
    op.create_index(op.f('ix_payments_customer'), 'payments', ['customer'], unique=False, schema=S, if_not_exists=True)
    op.create_index(op.f('ix_payments_order_id'), 'payments', ['order_id'], unique=False, schema=S, if_not_exists=True)
    op.create_table('policies',
    sa.Column('tenant', sa.String(length=64), nullable=False),
    sa.Column('yaml', sa.Text(), nullable=True),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=True),
    sa.PrimaryKeyConstraint('tenant'),
    schema=S, if_not_exists=True,
    )
    op.create_table('policy_versions',
    sa.Column('tenant', sa.String(length=64), nullable=False),
    sa.Column('version', sa.Integer(), autoincrement=False, nullable=False),
    sa.Column('yaml', sa.Text(), nullable=True),
    sa.Column('author', sa.String(length=120), nullable=True),
    sa.Column('note', sa.Text(), nullable=True),
    sa.Column('impact', sa.Text(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=True),
    sa.PrimaryKeyConstraint('tenant', 'version'),
    schema=S, if_not_exists=True,
    )
    op.create_table('privacy_requests',
    sa.Column('tenant', sa.String(length=64), nullable=False),
    sa.Column('id', sa.String(length=40), nullable=False),
    sa.Column('email', sa.String(length=320), nullable=True),
    sa.Column('kind', sa.String(length=16), nullable=True),
    sa.Column('status', sa.String(length=32), nullable=True),
    sa.Column('json', sa.Text(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=True),
    sa.PrimaryKeyConstraint('tenant', 'id'),
    schema=S, if_not_exists=True,
    )
    op.create_index(op.f('ix_privacy_requests_created_at'), 'privacy_requests', ['created_at'], unique=False, schema=S, if_not_exists=True)
    op.create_index(op.f('ix_privacy_requests_email'), 'privacy_requests', ['email'], unique=False, schema=S, if_not_exists=True)
    op.create_table('records',
    sa.Column('tenant', sa.String(length=64), nullable=False),
    sa.Column('tbl', sa.String(length=64), nullable=False),
    sa.Column('key', sa.String(length=120), nullable=False),
    sa.Column('json', sa.Text(), nullable=True),
    sa.Column('version', sa.Integer(), nullable=True),
    sa.Column('action_id', sa.String(length=40), nullable=True),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=True),
    sa.PrimaryKeyConstraint('tenant', 'tbl', 'key'),
    schema=S, if_not_exists=True,
    )
    op.create_table('rulings',
    sa.Column('tenant', sa.String(length=64), nullable=False),
    sa.Column('key', sa.String(length=200), nullable=False),
    sa.Column('action_id', sa.String(length=40), nullable=True),
    sa.Column('verdict', sa.Text(), nullable=True),
    sa.Column('ran', sa.Boolean(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=True),
    sa.PrimaryKeyConstraint('tenant', 'key'),
    schema=S, if_not_exists=True,
    )
    op.create_index(op.f('ix_rulings_action_id'), 'rulings', ['action_id'], unique=False, schema=S, if_not_exists=True)
    op.create_table('run_charges',
    sa.Column('tenant', sa.String(length=64), nullable=False),
    sa.Column('id', sa.String(length=32), nullable=False),
    sa.Column('visitor', sa.String(length=40), nullable=True),
    sa.Column('at', sa.Float(), nullable=False),
    sa.PrimaryKeyConstraint('tenant', 'id'),
    schema=S, if_not_exists=True,
    )
    op.create_index(op.f('ix_run_charges_at'), 'run_charges', ['at'], unique=False, schema=S, if_not_exists=True)
    op.create_index(op.f('ix_run_charges_visitor'), 'run_charges', ['visitor'], unique=False, schema=S, if_not_exists=True)
    op.create_table('run_sessions',
    sa.Column('tenant', sa.String(length=64), nullable=False),
    sa.Column('run_id', sa.String(length=96), nullable=False),
    sa.Column('untrusted', sa.Boolean(), nullable=False),
    sa.Column('personal', sa.Boolean(), nullable=False),
    sa.Column('actions', sa.Integer(), nullable=False),
    sa.Column('money', sa.Float(), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=True),
    sa.PrimaryKeyConstraint('tenant', 'run_id'),
    schema=S, if_not_exists=True,
    )
    op.create_index(op.f('ix_run_sessions_updated_at'), 'run_sessions', ['updated_at'], unique=False, schema=S, if_not_exists=True)
    op.create_table('runs',
    sa.Column('tenant', sa.String(length=64), nullable=False),
    sa.Column('run_id', sa.String(length=40), nullable=False),
    sa.Column('json', sa.Text(), nullable=True),
    sa.Column('decision', sa.String(length=16), nullable=True),
    sa.Column('readback_failed', sa.Boolean(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=True),
    sa.PrimaryKeyConstraint('tenant', 'run_id'),
    schema=S, if_not_exists=True,
    )
    op.create_index(op.f('ix_runs_created_at'), 'runs', ['created_at'], unique=False, schema=S, if_not_exists=True)
    op.create_table('sends',
    sa.Column('tenant', sa.String(length=64), nullable=False),
    sa.Column('agent_id', sa.String(length=64), nullable=False),
    sa.Column('day', sa.String(length=10), nullable=False),
    sa.Column('count', sa.Integer(), nullable=False),
    sa.PrimaryKeyConstraint('tenant', 'agent_id', 'day'),
    schema=S, if_not_exists=True,
    )
    op.create_table('settings',
    sa.Column('tenant', sa.String(length=64), nullable=False),
    sa.Column('json', sa.Text(), nullable=True),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=True),
    sa.PrimaryKeyConstraint('tenant'),
    schema=S, if_not_exists=True,
    )
    op.create_table('undo',
    sa.Column('tenant', sa.String(length=64), nullable=False),
    sa.Column('action_id', sa.String(length=40), nullable=False),
    sa.Column('tool', sa.String(length=40), nullable=True),
    sa.Column('target', sa.Text(), nullable=True),
    sa.Column('before', sa.Text(), nullable=True),
    sa.Column('after', sa.Text(), nullable=True),
    sa.Column('undone_by', sa.String(length=40), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=True),
    sa.PrimaryKeyConstraint('tenant', 'action_id'),
    schema=S, if_not_exists=True,
    )
    op.create_table('vault',
    sa.Column('tenant', sa.String(length=64), nullable=False),
    sa.Column('subject_id', sa.String(length=40), nullable=False),
    sa.Column('action_id', sa.String(length=96), nullable=False),
    sa.Column('payload', sa.Text(), nullable=True),
    sa.PrimaryKeyConstraint('tenant', 'subject_id', 'action_id'),
    schema=S, if_not_exists=True,
    )
    op.create_table('workspace_gen',
    sa.Column('tenant', sa.String(length=64), nullable=False),
    sa.Column('gen', sa.Integer(), nullable=False),
    sa.PrimaryKeyConstraint('tenant'),
    schema=S, if_not_exists=True,
    )
    op.create_table('workspaces',
    sa.Column('id', sa.String(length=64), nullable=False),
    sa.Column('name', sa.String(length=120), nullable=True),
    sa.Column('kind', sa.String(length=16), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=True),
    sa.PrimaryKeyConstraint('id'),
    schema=S, if_not_exists=True,
    )
    lock_down_all()


def downgrade() -> None:
    raise NotImplementedError("the baseline is not reversible; restore from a backup instead")
