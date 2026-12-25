"""remove teams.only_my_pushes

The "Only send a message when my own push broke it" switch was taken out of Team Settings and nothing reads
this column any more. Going back (downgrade) puts the column back, off for every team, as migration 0004 made it.

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-12
"""
from alembic import op
import sqlalchemy as sa


revision = '0006'
down_revision = '0005'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('teams') as batch:
        batch.drop_column('only_my_pushes')


def downgrade() -> None:
    with op.batch_alter_table('teams') as batch:
        batch.add_column(sa.Column('only_my_pushes', sa.Boolean(), nullable=False, server_default=sa.false()))
