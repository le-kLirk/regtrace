"""a team can send Discord messages only for the leader's own commits

When teammates each run their own copy of RegTrace with the same Discord link, one push gave one message
from every copy. With teams.only_my_pushes on, a copy only posts about its own user's commits.
It is off for every team until somebody turns it on in Team Settings.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-11
"""
from alembic import op
import sqlalchemy as sa


revision = '0004'
down_revision = '0003'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('teams') as batch:
        batch.add_column(sa.Column('only_my_pushes', sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    with op.batch_alter_table('teams') as batch:
        batch.drop_column('only_my_pushes')
