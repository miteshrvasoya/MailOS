"""provider-neutral schema

Renames Gmail-specific columns/tables so other mail providers can reuse them:
  emailinsight.gmail_message_id -> provider_message_id
  emailaction.gmail_label_id    -> provider_label_id
  user.last_history_id          -> sync_cursor
  gmail_label                   -> mail_label (gmail_id -> provider_label_id)
and adds user.provider (existing rows become 'gmail').

Pure renames: data is preserved and the downgrade restores the old names.
GmailWatch, ProcessedMessage and GoogleCredential stay Gmail-specific.

Revision ID: e1f2a3b4c5d6
Revises: b5eb4309bdb8
Create Date: 2026-12-04 00:00:00.000000
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'e1f2a3b4c5d6'
down_revision: Union[str, None] = 'b5eb4309bdb8'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # emailinsight
    op.alter_column('emailinsight', 'gmail_message_id', new_column_name='provider_message_id')
    op.execute('ALTER INDEX ix_emailinsight_gmail_message_id RENAME TO ix_emailinsight_provider_message_id')

    # emailaction
    op.alter_column('emailaction', 'gmail_label_id', new_column_name='provider_label_id')

    # user
    op.alter_column('user', 'last_history_id', new_column_name='sync_cursor')
    op.add_column('user', sa.Column('provider', sa.String(), nullable=False, server_default='gmail'))

    # gmail_label -> mail_label
    op.rename_table('gmail_label', 'mail_label')
    op.alter_column('mail_label', 'gmail_id', new_column_name='provider_label_id')
    op.execute('ALTER INDEX ix_gmail_label_gmail_id RENAME TO ix_mail_label_provider_label_id')
    op.execute('ALTER INDEX ix_gmail_label_id RENAME TO ix_mail_label_id')
    op.execute('ALTER INDEX ix_gmail_label_user_id RENAME TO ix_mail_label_user_id')
    op.execute('ALTER INDEX gmail_label_pkey RENAME TO mail_label_pkey')
    op.execute('ALTER TABLE mail_label RENAME CONSTRAINT gmail_label_user_id_fkey TO mail_label_user_id_fkey')


def downgrade() -> None:
    op.execute('ALTER TABLE mail_label RENAME CONSTRAINT mail_label_user_id_fkey TO gmail_label_user_id_fkey')
    op.execute('ALTER INDEX mail_label_pkey RENAME TO gmail_label_pkey')
    op.execute('ALTER INDEX ix_mail_label_user_id RENAME TO ix_gmail_label_user_id')
    op.execute('ALTER INDEX ix_mail_label_id RENAME TO ix_gmail_label_id')
    op.execute('ALTER INDEX ix_mail_label_provider_label_id RENAME TO ix_gmail_label_gmail_id')
    op.alter_column('mail_label', 'provider_label_id', new_column_name='gmail_id')
    op.rename_table('mail_label', 'gmail_label')

    op.drop_column('user', 'provider')
    op.alter_column('user', 'sync_cursor', new_column_name='last_history_id')

    op.alter_column('emailaction', 'provider_label_id', new_column_name='gmail_label_id')

    op.execute('ALTER INDEX ix_emailinsight_provider_message_id RENAME TO ix_emailinsight_gmail_message_id')
    op.alter_column('emailinsight', 'provider_message_id', new_column_name='gmail_message_id')
