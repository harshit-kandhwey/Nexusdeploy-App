"""task_watchers (G4)

Revision ID: d4f8b6c1a730
Revises: c9e5a3f7b210
Create Date: 2026-09-27 15:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'd4f8b6c1a730'
down_revision = 'c9e5a3f7b210'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'task_watchers',
        sa.Column('task_id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(['task_id'], ['tasks.id']),
        sa.ForeignKeyConstraint(['user_id'], ['users.id']),
        sa.PrimaryKeyConstraint('task_id', 'user_id'),
    )
    # A comment on a task looks up its watchers; the composite PK already covers task_id-first
    # lookups, so no separate index is needed for that direction.


def downgrade():
    op.drop_table('task_watchers')
