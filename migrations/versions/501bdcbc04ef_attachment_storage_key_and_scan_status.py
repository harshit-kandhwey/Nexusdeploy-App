"""attachments: storage_key rename, scan_status

Revision ID: 501bdcbc04ef
Revises: f1b8c6d3a297
Create Date: 2026-09-22 12:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = '501bdcbc04ef'
down_revision = 'f1b8c6d3a297'
branch_labels = None
depends_on = None


def upgrade():
    # s3_key -> storage_key: F1 is the first feature to actually write this column
    # (no upload endpoint existed before), so a straight rename carries no data risk.
    # scan_status: not-null with a server default so existing rows (there are none
    # in practice, but a rolling deploy could insert one mid-migration) land 'pending'
    # rather than NULL, matching the F1 quarantine-until-scanned rule.
    with op.batch_alter_table('attachments', schema=None) as batch_op:
        batch_op.alter_column('s3_key', new_column_name='storage_key')
        batch_op.add_column(
            sa.Column('scan_status', sa.String(length=20), nullable=False, server_default='pending')
        )


def downgrade():
    with op.batch_alter_table('attachments', schema=None) as batch_op:
        batch_op.drop_column('scan_status')
        batch_op.alter_column('storage_key', new_column_name='s3_key')
