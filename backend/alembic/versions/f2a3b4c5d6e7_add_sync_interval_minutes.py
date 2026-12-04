"""add user.sync_interval_minutes

The User model has had sync_interval_minutes (default 60) without a migration,
so databases built purely from migrations failed on any user query. Databases
that already have the column (e.g. created outside alembic) are left untouched.

Revision ID: f2a3b4c5d6e7
Revises: e1f2a3b4c5d6
Create Date: 2026-12-04 00:00:00.000000
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'f2a3b4c5d6e7'
down_revision: Union[str, None] = 'e1f2a3b4c5d6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    cols = {c['name'] for c in sa.inspect(op.get_bind()).get_columns('user')}
    if 'sync_interval_minutes' not in cols:
        op.add_column(
            'user',
            sa.Column('sync_interval_minutes', sa.Integer(), nullable=False, server_default='60'),
        )


def downgrade() -> None:
    # Intentionally a no-op: the column may predate this migration (it can exist
    # in databases created outside alembic), and dropping it would lose user data.
    pass
