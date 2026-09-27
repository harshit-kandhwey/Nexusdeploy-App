"""api_keys table (G6)

Revision ID: a8f2c4d6e910
Revises: e2a7c5b91d34
Create Date: 2026-09-27 12:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'a8f2c4d6e910'
down_revision = 'e2a7c5b91d34'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'api_keys',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=False),
        sa.Column('name', sa.String(length=100), nullable=False),
        # SHA-256 hex digest of the key; the plaintext is shown once, at creation, and never stored.
        sa.Column('key_hash', sa.String(length=64), nullable=False),
        # Only "read" exists today; the column is a string, not a bitmask, so a future
        # scope needs no migration to add, just a new accepted value.
        sa.Column('scope', sa.String(length=20), nullable=False, server_default='read'),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('last_used_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('revoked_at', sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(['user_id'], ['users.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    # Every request presenting a key looks it up by hash; unique so two keys can never collide.
    op.create_index('ix_api_keys_key_hash', 'api_keys', ['key_hash'], unique=True)
    # Listing "my keys" filters by user_id.
    op.create_index('ix_api_keys_user_id', 'api_keys', ['user_id'])


def downgrade():
    op.drop_index('ix_api_keys_user_id', table_name='api_keys')
    op.drop_index('ix_api_keys_key_hash', table_name='api_keys')
    op.drop_table('api_keys')
