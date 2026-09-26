"""users.email_verified_at

Revision ID: b4e8d2f1a936
Revises: d19608d64e77
Create Date: 2026-09-26 10:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'b4e8d2f1a936'
down_revision = 'd19608d64e77'
branch_labels = None
depends_on = None


def upgrade():
    # Plain add_column, not batch_alter_table -- see 7c3f9a2e5b18.
    op.add_column('users', sa.Column('email_verified_at', sa.DateTime(timezone=True), nullable=True))


def downgrade():
    op.drop_column('users', 'email_verified_at')
