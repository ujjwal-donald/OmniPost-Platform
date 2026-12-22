"""Monthly brand report: the agency's logo and the plan feature.

- workspaces.logo_storage_key   the agency's uploaded logo (a storage key; the
                                link is made each time it is shown)
- feature branded_reports       registered, ON in every existing plan

Revision ID: 0017_monthly_reports
Revises: 0016_ai_workspace_switch
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0017_monthly_reports"
down_revision = "0016_ai_workspace_switch"
branch_labels = None
depends_on = None

KEY = "branded_reports"


def upgrade() -> None:
    op.add_column("workspaces", sa.Column("logo_storage_key", sa.String(500), nullable=True))

    features = sa.table("features", sa.column("key"), sa.column("name"), sa.column("description"),
                        sa.column("value_type", postgresql.ENUM(name="feature_value_type", create_type=False)),
                        sa.column("category"), sa.column("global_enabled"), sa.column("is_active"))
    op.bulk_insert(features, [
        {"key": KEY, "name": "Monthly brand reports",
         "description": "A monthly report for each brand, with the agency's logo, to print or save as PDF.",
         "value_type": "boolean", "category": "Reports", "global_enabled": True, "is_active": True},
    ])
    op.execute(sa.text(
        "INSERT INTO plan_features (plan_id, feature_key, enabled, limit_value) "
        "SELECT id, :key, true, NULL FROM plans ON CONFLICT DO NOTHING"
    ).bindparams(key=KEY))


def downgrade() -> None:
    op.execute(f"DELETE FROM workspace_feature_overrides WHERE feature_key = '{KEY}'")
    op.execute(f"DELETE FROM plan_features WHERE feature_key = '{KEY}'")
    op.execute(f"DELETE FROM features WHERE key = '{KEY}'")
    op.drop_column("workspaces", "logo_storage_key")
