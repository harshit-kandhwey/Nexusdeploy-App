"""teams.status (G4)

Revision ID: b3d7f1a2c8e4
Revises: a8f2c4d6e910
Create Date: 2026-09-27 13:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'b3d7f1a2c8e4'
down_revision = 'a8f2c4d6e910'
branch_labels = None
depends_on = None


def upgrade():
    # Plain add_column, not batch_alter_table: see e2a7c5b91d34 and the note in 7c3f9a2e5b18 --
    # SQLite 3.35+ supports ADD COLUMN natively, and batch mode's table recreation would
    # silently drop the users table's two expression indexes (e7a3b1c94d05), which Alembic
    # cannot reflect.
    op.add_column('teams', sa.Column('status', sa.String(length=20), nullable=False, server_default='active'))


def downgrade():
    op.drop_column('teams', 'status')
