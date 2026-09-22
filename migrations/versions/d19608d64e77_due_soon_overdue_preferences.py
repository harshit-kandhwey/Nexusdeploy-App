"""due-soon and overdue email preferences

Revision ID: d19608d64e77
Revises: 7c3f9a2e5b18
Create Date: 2026-09-22 16:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'd19608d64e77'
down_revision = '7c3f9a2e5b18'
branch_labels = None
depends_on = None


def upgrade():
    # Plain add_column, not batch_alter_table -- see 7c3f9a2e5b18: batch mode
    # recreates the whole table on SQLite, which would silently drop the two
    # expression indexes (e7a3b1c94d05) that SQLAlchemy can't reflect.
    op.add_column('users', sa.Column('notify_email_on_due_soon', sa.Boolean(), nullable=False, server_default=sa.true()))
    op.add_column('users', sa.Column('notify_email_on_overdue', sa.Boolean(), nullable=False, server_default=sa.true()))


def downgrade():
    op.drop_column('users', 'notify_email_on_overdue')
    op.drop_column('users', 'notify_email_on_due_soon')
