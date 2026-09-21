"""store timestamps with a time zone

Revision ID: f1b8c6d3a297
Revises: e7a3b1c94d05
Create Date: 2026-09-21 15:00:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = 'f1b8c6d3a297'
down_revision = 'e7a3b1c94d05'
branch_labels = None
depends_on = None

# Every timestamp column. All were written with datetime.utcnow(), so the values already
# are UTC wall-clock times: reading them "AT TIME ZONE 'UTC'" labels them without moving them.
COLUMNS = [
    ('attachments', 'created_at'),
    ('audit_logs', 'created_at'),
    ('comments', 'created_at'),
    ('comments', 'updated_at'),
    ('projects', 'created_at'),
    ('projects', 'updated_at'),
    ('tasks', 'due_date'),
    ('tasks', 'created_at'),
    ('tasks', 'updated_at'),
    ('tasks', 'completed_at'),
    ('teams', 'created_at'),
    ('teams', 'updated_at'),
    ('users', 'created_at'),
    ('users', 'updated_at'),
]


def upgrade():
    # SQLite has no time zone type (the column type is only a label there), so only
    # PostgreSQL changes. Each ALTER rewrites its table under an exclusive lock, which
    # is brief at this size. The previous app version keeps working against the new
    # columns: it writes naive UTC values, which PostgreSQL reads in the session zone
    # (UTC on managed PostgreSQL), and it reads aware values it formats with an offset.
    if op.get_bind().dialect.name != 'postgresql':
        return
    for table, column in COLUMNS:
        op.alter_column(
            table,
            column,
            existing_type=sa.DateTime(),
            type_=sa.DateTime(timezone=True),
            postgresql_using=f"{column} AT TIME ZONE 'UTC'",
        )


def downgrade():
    if op.get_bind().dialect.name != 'postgresql':
        return
    for table, column in COLUMNS:
        op.alter_column(
            table,
            column,
            existing_type=sa.DateTime(timezone=True),
            type_=sa.DateTime(),
            postgresql_using=f"{column} AT TIME ZONE 'UTC'",
        )
