"""mention notification preference (G4)

Revision ID: 4ee6a65c260c
Revises: 6667a0e1f7fa
Create Date: 2026-09-27 18:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = '4ee6a65c260c'
down_revision = '6667a0e1f7fa'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('users', sa.Column('notify_email_on_mention', sa.Boolean(), nullable=False, server_default=sa.true()))


def downgrade():
    op.drop_column('users', 'notify_email_on_mention')
