"""tasks.labels (G4)

Revision ID: c9e5a3f7b210
Revises: b3d7f1a2c8e4
Create Date: 2026-09-27 14:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'c9e5a3f7b210'
down_revision = 'b3d7f1a2c8e4'
branch_labels = None
depends_on = None


def upgrade():
    # Plain add_column, not batch_alter_table -- see e2a7c5b91d34 and 7c3f9a2e5b18: SQLite
    # 3.35+ supports ADD COLUMN natively, and batch mode's table recreation would silently
    # drop the users table's two expression indexes (e7a3b1c94d05), which Alembic cannot reflect.
    op.add_column('tasks', sa.Column('labels', sa.JSON(), nullable=False, server_default='[]'))


def downgrade():
    op.drop_column('tasks', 'labels')
