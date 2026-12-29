"""Indexes for the three lists that read a whole table to show one page:
the staff activity log, a workspace's monthly usage, and a brand's posts.

Revision ID: 0021_speed_indexes
Revises: 0020_post_metrics
"""
from alembic import op

revision = "0021_speed_indexes"
down_revision = "0020_post_metrics"
branch_labels = None
depends_on = None

INDEXES = (
    ("ix_audit_events_created_at", "audit_events", ["created_at"]),
    ("ix_usage_logs_workspace_operation_created", "usage_logs", ["workspace_id", "operation", "created_at"]),
    ("ix_posts_brand_updated", "posts", ["brand_id", "updated_at"]),
)


def upgrade() -> None:
    for name, table, columns in INDEXES:
        op.create_index(name, table, columns)


def downgrade() -> None:
    for name, table, _ in reversed(INDEXES):
        op.drop_index(name, table_name=table)
