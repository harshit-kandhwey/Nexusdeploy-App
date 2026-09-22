"""notifications table and per-user email preferences

Revision ID: 7c3f9a2e5b18
Revises: 501bdcbc04ef
Create Date: 2026-09-22 14:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = '7c3f9a2e5b18'
down_revision = '501bdcbc04ef'
branch_labels = None
depends_on = None


def upgrade():
    # Preferences control the email channel only; the in-app notification is
    # always written. Not-null with a true default so an existing user (and a
    # rolling deploy inserting one mid-migration) keeps today's behaviour
    # (every event emails) until they opt out.
    #
    # Plain add_column, not batch_alter_table: SQLite supports ADD COLUMN with a
    # constant default natively, no table recreation needed. That matters here
    # specifically -- users carries two expression indexes (ix_users_username_lower,
    # ix_users_email_lower, from e7a3b1c94d05) that SQLAlchemy cannot reflect, so
    # SQLite's batch-mode table recreation (what batch_alter_table uses) would
    # silently drop them, since Alembic never knew to recreate them.
    op.add_column('users', sa.Column('notify_email_on_assignment', sa.Boolean(), nullable=False, server_default=sa.true()))
    op.add_column('users', sa.Column('notify_email_on_comment', sa.Boolean(), nullable=False, server_default=sa.true()))

    op.create_table(
        'notifications',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('user_id', sa.Integer(), nullable=False),
        sa.Column('event_type', sa.String(length=50), nullable=False),
        sa.Column('title', sa.String(length=255), nullable=False),
        sa.Column('body', sa.Text(), nullable=True),
        sa.Column('entity_type', sa.String(length=50), nullable=True),
        sa.Column('entity_id', sa.Integer(), nullable=True),
        sa.Column('read_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(['user_id'], ['users.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    # The list route always filters by user and sorts by recency; one index serves both.
    op.create_index('ix_notifications_user_id_created_at', 'notifications', ['user_id', 'created_at'])


def downgrade():
    op.drop_index('ix_notifications_user_id_created_at', table_name='notifications')
    op.drop_table('notifications')
    # Plain drop_column, not batch_alter_table -- see the note in upgrade(): SQLite
    # 3.35+ supports DROP COLUMN natively, and batch mode's table recreation would
    # silently drop the users table's two expression indexes (e7a3b1c94d05).
    op.drop_column('users', 'notify_email_on_comment')
    op.drop_column('users', 'notify_email_on_assignment')
