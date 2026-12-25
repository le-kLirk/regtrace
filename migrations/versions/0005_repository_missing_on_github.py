"""remember that a repository is no longer on GitHub

The watcher sets repositories.missing_on_github when GitHub says it has no such repository (deleted,
renamed, or our app was removed from it). The pages then show a notice with a button to remove it.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-11
"""
from alembic import op
import sqlalchemy as sa


revision = '0005'
down_revision = '0004'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('repositories') as batch:
        batch.add_column(sa.Column('missing_on_github', sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    with op.batch_alter_table('repositories') as batch:
        batch.drop_column('missing_on_github')
