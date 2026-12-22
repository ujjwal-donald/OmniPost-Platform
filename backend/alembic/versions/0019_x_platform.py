"""X (formerly Twitter) as a fourth platform.

- social_platform 'x'
- feature x_publishing   registered; ON wherever a plan has LinkedIn. X charges
                         for every post, so review this before selling a plan.

Revision ID: 0019_x_platform
Revises: 0018_publish_progress
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0019_x_platform"
down_revision = "0018_publish_progress"
branch_labels = None
depends_on = None

KEY = "x_publishing"


def upgrade() -> None:
    op.execute("ALTER TYPE social_platform ADD VALUE IF NOT EXISTS 'x'")
    features = sa.table("features", sa.column("key"), sa.column("name"), sa.column("description"),
                        sa.column("value_type", postgresql.ENUM(name="feature_value_type", create_type=False)),
                        sa.column("category"), sa.column("global_enabled"), sa.column("is_active"))
    op.bulk_insert(features, [
        {"key": KEY, "name": "X publishing",
         "description": "Connect X (Twitter) accounts and publish to them. X charges for every post.",
         "value_type": "boolean", "category": "Publishing", "global_enabled": True, "is_active": True},
    ])
    op.execute(sa.text(
        "INSERT INTO plan_features (plan_id, feature_key, enabled, limit_value) "
        "SELECT p.id, :key, COALESCE(li.enabled, false), NULL FROM plans p "
        "LEFT JOIN plan_features li ON li.plan_id = p.id AND li.feature_key = 'linkedin_publishing' "
        "ON CONFLICT DO NOTHING"
    ).bindparams(key=KEY))


def downgrade() -> None:
    op.execute(f"DELETE FROM workspace_feature_overrides WHERE feature_key = '{KEY}'")
    op.execute(f"DELETE FROM plan_features WHERE feature_key = '{KEY}'")
    op.execute(f"DELETE FROM features WHERE key = '{KEY}'")
    # PostgreSQL cannot drop an enum value; remove the rows that use it.
    op.execute("DELETE FROM publish_jobs WHERE social_account_id IN "
               "(SELECT id FROM social_accounts WHERE platform::text = 'x')")
    op.execute("DELETE FROM social_accounts WHERE platform::text = 'x'")
