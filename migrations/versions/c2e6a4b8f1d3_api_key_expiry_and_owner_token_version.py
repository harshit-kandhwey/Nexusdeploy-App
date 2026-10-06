"""api_keys: expires_at and owner_token_version

An API key now expires, and stops working when its owner's token_version moves on (a password
change or a deactivation), the same event that ends the owner's sessions.

Revision ID: c2e6a4b8f1d3
Revises: 4ee6a65c260c
Create Date: 2026-10-06 10:00:00.000000

"""

from datetime import datetime, timedelta, timezone

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision = "c2e6a4b8f1d3"
down_revision = "4ee6a65c260c"
branch_labels = None
depends_on = None

# A key that was already live gets this long from the migration, then expires like any other.
LEGACY_KEY_DAYS = 90


def upgrade():
    # Nullable: a key written by an instance that predates the column (a rolling deploy) has no expiry.
    op.add_column("api_keys", sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True))
    # server_default fills existing rows and lets the previous app version keep inserting keys. Such a
    # key gets 0, so it is refused once its owner's token_version is above 0: it fails closed.
    op.add_column("api_keys", sa.Column("owner_token_version", sa.Integer(), server_default="0", nullable=False))

    bind = op.get_bind()
    bind.execute(
        sa.text(
            "UPDATE api_keys SET owner_token_version = "
            "(SELECT users.token_version FROM users WHERE users.id = api_keys.user_id)"
        )
    )
    expiry = datetime.now(timezone.utc) + timedelta(days=LEGACY_KEY_DAYS)
    bind.execute(
        sa.text("UPDATE api_keys SET expires_at = :expiry WHERE revoked_at IS NULL"),
        {"expiry": expiry},
    )


def downgrade():
    op.drop_column("api_keys", "owner_token_version")
    op.drop_column("api_keys", "expires_at")
