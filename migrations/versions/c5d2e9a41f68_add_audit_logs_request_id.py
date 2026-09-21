"""add audit_logs.request_id

Revision ID: c5d2e9a41f68
Revises: a3c81e5d2b47
Create Date: 2026-09-21 12:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'c5d2e9a41f68'
down_revision = 'a3c81e5d2b47'
branch_labels = None
depends_on = None


def upgrade():
    # Nullable and without a default: existing rows have no request, and the
    # previous app version keeps inserting during a rolling deploy.
    with op.batch_alter_table('audit_logs', schema=None) as batch_op:
        batch_op.add_column(sa.Column('request_id', sa.String(length=64), nullable=True))


def downgrade():
    with op.batch_alter_table('audit_logs', schema=None) as batch_op:
        batch_op.drop_column('request_id')
