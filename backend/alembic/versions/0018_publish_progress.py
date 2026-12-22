"""Instagram formats: remember a half-finished publish.

- publish_jobs.publish_progress   Meta's container ids, so a retry continues
                                  with the same upload

Revision ID: 0018_publish_progress
Revises: 0017_monthly_reports
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0018_publish_progress"
down_revision = "0017_monthly_reports"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("publish_jobs", sa.Column("publish_progress", postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("publish_jobs", "publish_progress")
