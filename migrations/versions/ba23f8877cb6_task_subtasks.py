"""task subtasks (G4)

Revision ID: ba23f8877cb6
Revises: d4f8b6c1a730
Create Date: 2026-09-27 16:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'ba23f8877cb6'
down_revision = 'd4f8b6c1a730'
branch_labels = None
depends_on = None


def upgrade():
    # SQLite has no ALTER TABLE ADD CONSTRAINT, so adding a foreign key needs batch mode
    # (table recreation) here -- unlike the plain add_column used elsewhere in this repo.
    # The tasks table carries no expression indexes, so recreation is safe (see
    # migrations/versions/d4f8b6c1a730_task_watchers.py's neighbours for the drop-index trap
    # that ruled batch mode out there).
    with op.batch_alter_table('tasks') as batch_op:
        batch_op.add_column(sa.Column('parent_task_id', sa.Integer(), nullable=True))
        batch_op.create_foreign_key(
            'fk_tasks_parent_task_id_tasks',
            'tasks',
            ['parent_task_id'],
            ['id'],
            ondelete='SET NULL',
        )
        # A task's own page lists its subtasks by parent_task_id; this is the lookup that index serves.
        batch_op.create_index('ix_tasks_parent_task_id', ['parent_task_id'])


def downgrade():
    with op.batch_alter_table('tasks') as batch_op:
        batch_op.drop_index('ix_tasks_parent_task_id')
        batch_op.drop_constraint('fk_tasks_parent_task_id_tasks', type_='foreignkey')
        batch_op.drop_column('parent_task_id')
