"""pending_deletions: stored objects whose removal failed, retried by beat

Revision ID: e5b3d7a91c24
Revises: d8a1f3c5b7e2
Create Date: 2026-10-08 09:00:00.000000

"""

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision = "e5b3d7a91c24"
down_revision = "d8a1f3c5b7e2"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "pending_deletions",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("storage_key", sa.String(length=500), nullable=False),
        sa.Column("reason", sa.String(length=100), nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("last_error", sa.String(length=100), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("storage_key"),
    )
    op.create_index(op.f("ix_pending_deletions_next_attempt_at"), "pending_deletions", ["next_attempt_at"], unique=False)


def downgrade():
    op.drop_index(op.f("ix_pending_deletions_next_attempt_at"), table_name="pending_deletions")
    op.drop_table("pending_deletions")
