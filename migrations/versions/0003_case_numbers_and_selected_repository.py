"""case numbers per repository, and the repository a user picked in the sidebar

Every repository counts its own cases 1, 2, 3 ... (cases.number, unique together with repo_id).
Cases that already exist are numbered by their id inside each repository, oldest first.
users.selected_team_id remembers which of the user's repositories the sidebar has open.
It has no foreign key on purpose, because teams already point to users (the leader).

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-09
"""
from alembic import op
import sqlalchemy as sa


revision = '0003'
down_revision = '0002'
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 1. Add the column empty, so old rows are allowed for a moment
    with op.batch_alter_table('cases') as batch:
        batch.add_column(sa.Column('number', sa.Integer(), nullable=True))

    # 2. Number the old cases 1, 2, 3 ... inside each repository, oldest first
    cases = sa.table('cases', sa.column('id', sa.Integer), sa.column('repo_id', sa.Integer),
                     sa.column('number', sa.Integer))
    bind = op.get_bind()
    last = {}
    for case_id, repo_id in bind.execute(sa.select(cases.c.id, cases.c.repo_id).order_by(cases.c.repo_id, cases.c.id)):
        last[repo_id] = last.get(repo_id, 0) + 1
        bind.execute(cases.update().where(cases.c.id == case_id).values(number=last[repo_id]))

    # 3. Now every row has a number: make it required and unique inside the repository
    with op.batch_alter_table('cases') as batch:
        batch.alter_column('number', existing_type=sa.Integer(), nullable=False)
        batch.create_unique_constraint('uq_cases_repo_number', ['repo_id', 'number'])

    with op.batch_alter_table('users') as batch:
        batch.add_column(sa.Column('selected_team_id', sa.Integer(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('users') as batch:
        batch.drop_column('selected_team_id')
    with op.batch_alter_table('cases') as batch:
        batch.drop_constraint('uq_cases_repo_number', type_='unique')
        batch.drop_column('number')
