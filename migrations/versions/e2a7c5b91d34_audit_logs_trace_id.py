"""audit_logs.trace_id

Revision ID: e2a7c5b91d34
Revises: b4e8d2f1a936
Create Date: 2026-09-26 12:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'e2a7c5b91d34'
down_revision = 'b4e8d2f1a936'
branch_labels = None
depends_on = None


def upgrade():
    # Plain add_column, not batch_alter_table -- see 7c3f9a2e5b18.
    op.add_column('audit_logs', sa.Column('trace_id', sa.String(length=32), nullable=True))


def downgrade():
    op.drop_column('audit_logs', 'trace_id')
