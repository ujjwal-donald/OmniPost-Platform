"""When the last database backup was made, and whether a copy is in a second
place. Written by the `backup` service (deploy/backup), read by the staff
console and by the hourly check that raises an alert when backups stop.

Revision ID: 0023_backup_runs
Revises: 0022_staff_second_step
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0023_backup_runs"
down_revision = "0022_staff_second_step"
branch_labels = None
depends_on = None

ROLE = "omnipost_admin"


def upgrade() -> None:
    # Not used in this transaction (PostgreSQL forbids that), only added.
    op.execute("ALTER TYPE admin_alert_type ADD VALUE IF NOT EXISTS 'backup_missing'")
    op.create_table(
        "backup_runs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("file_name", sa.String(100), nullable=True),              # NULL = it failed
        sa.Column("size_bytes", sa.BigInteger(), nullable=True),
        sa.Column("stored_offsite_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
    )
    op.create_index("ix_backup_runs_finished_at", "backup_runs", ["finished_at"])
    op.execute(f"GRANT SELECT ON backup_runs TO {ROLE}")


def downgrade() -> None:
    op.drop_table("backup_runs")   # the enum value stays: PostgreSQL can't remove one
