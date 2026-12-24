"""Performance numbers for published posts (plan §3, stage B-1).

- post_metric_snapshots    what the platform reported for one publish job at one
                           age of the post (1h, 24h, 3d...). Counts only: no
                           names, no comment text, no raw platform answers.
- feature post_analytics   registered, included in every plan, but OFF for
                           everyone until Meta has approved the permissions.

Revision ID: 0020_post_metrics
Revises: 0019_x_platform
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0020_post_metrics"
down_revision = "0019_x_platform"
branch_labels = None
depends_on = None

KEY = "post_analytics"
METRICS = ("views", "reach", "likes", "comments", "shares", "saves", "clicks")


def upgrade() -> None:
    op.create_table(
        "post_metric_snapshots",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("publish_job_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("publish_jobs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("stage", sa.String(8), nullable=False),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        *(sa.Column(m, sa.BigInteger(), nullable=True) for m in METRICS),
        sa.Column("error", sa.String(20), nullable=True),
        sa.UniqueConstraint("publish_job_id", "stage", name="uq_post_metric_job_stage"),
    )
    features = sa.table("features", sa.column("key"), sa.column("name"), sa.column("description"),
                        sa.column("value_type", postgresql.ENUM(name="feature_value_type", create_type=False)),
                        sa.column("category"), sa.column("global_enabled"), sa.column("is_active"))
    op.bulk_insert(features, [
        {"key": KEY, "name": "Performance numbers",
         "description": "Views, likes, comments and shares of published posts, an Analytics page, and the same "
                        "numbers in the monthly report. Needs Meta's approval before real accounts have numbers.",
         "value_type": "boolean", "category": "Reports", "global_enabled": False, "is_active": True},
    ])
    op.execute(sa.text(
        "INSERT INTO plan_features (plan_id, feature_key, enabled, limit_value) "
        "SELECT id, :key, true, NULL FROM plans ON CONFLICT DO NOTHING"
    ).bindparams(key=KEY))


def downgrade() -> None:
    op.execute(f"DELETE FROM workspace_feature_overrides WHERE feature_key = '{KEY}'")
    op.execute(f"DELETE FROM plan_features WHERE feature_key = '{KEY}'")
    op.execute(f"DELETE FROM features WHERE key = '{KEY}'")
    op.drop_table("post_metric_snapshots")
