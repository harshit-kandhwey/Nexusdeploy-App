"""lowercase user identifiers and make them unique case-insensitively

Revision ID: e7a3b1c94d05
Revises: c5d2e9a41f68
Create Date: 2026-09-21 14:00:00.000000

"""
from collections import defaultdict

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'e7a3b1c94d05'
down_revision = 'c5d2e9a41f68'
branch_labels = None
depends_on = None


def _case_collisions(bind, column):
    """Groups of user ids whose `column` differs only by case. Ids only: emails are personal data."""
    groups = defaultdict(list)
    for user_id, value in bind.execute(sa.text(f"SELECT id, {column} FROM users")):
        groups[value.lower()].append(user_id)
    return [ids for ids in groups.values() if len(ids) > 1]


def upgrade():
    bind = op.get_bind()

    problems = []
    for column in ("username", "email"):
        for ids in _case_collisions(bind, column):
            problems.append(f"users {sorted(ids)} have the same {column} apart from letter case")
    if problems:
        raise RuntimeError(
            "Cannot make user identifiers case-insensitive: "
            + "; ".join(problems)
            + ". Rename or remove one of each pair, then run the migration again."
        )

    # The application already writes lowercase and reads case-insensitively, so this
    # only normalises rows written before that. An old app instance that inserts a
    # mixed-case row while this runs is refused by the index below and reports 409.
    bind.execute(sa.text("UPDATE users SET username = lower(username) WHERE username <> lower(username)"))
    bind.execute(sa.text("UPDATE users SET email = lower(email) WHERE email <> lower(email)"))

    op.create_index('ix_users_username_lower', 'users', [sa.text('lower(username)')], unique=True)
    op.create_index('ix_users_email_lower', 'users', [sa.text('lower(email)')], unique=True)


def downgrade():
    # The lowercased values stay lowercase: the original case is not recoverable.
    op.drop_index('ix_users_email_lower', table_name='users')
    op.drop_index('ix_users_username_lower', table_name='users')
