"""time_entries (G4)

Revision ID: 6667a0e1f7fa
Revises: ba23f8877cb6
Create Date: 2026-09-27 17:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = '6667a0e1f7fa'
down_revision = 'ba23f8877cb6'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'time_entries',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('task_id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=False),
        sa.Column('minutes', sa.Integer(), nullable=False),
        sa.Column('note', sa.String(length=500), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(['task_id'], ['tasks.id']),
        sa.ForeignKeyConstraint(['user_id'], ['users.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    # A task's own page sums and lists its entries by task_id; this is the lookup that index serves.
    op.create_index('ix_time_entries_task_id', 'time_entries', ['task_id'])


def downgrade():
    op.drop_index('ix_time_entries_task_id', table_name='time_entries')
    op.drop_table('time_entries')
