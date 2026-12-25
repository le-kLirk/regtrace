"""add commit message to cases

The Case Detail screen shows the guilty commit's message, and the Cases search can find it.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-08
"""
from alembic import op
import sqlalchemy as sa


revision = '0002'
down_revision = '0001'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('cases', sa.Column('commit_message', sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column('cases', 'commit_message')
