"""Client memory: rules a client's posts must follow, and the wording each
change request was about (docs/client_memory_plan.md, stage 1).

- client_rules          written by the team, or made from a comment
- change_request_texts  the post's words when changes were asked for
- feature client_memory registered, included in every plan, but OFF for
                        everyone until it is released

No grant for omnipost_admin: platform staff can't read either table.

Revision ID: 0024_client_memory
Revises: 0023_backup_runs
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0024_client_memory"
down_revision = "0023_backup_runs"
branch_labels = None
depends_on = None

KEY = "client_memory"
_UUID = postgresql.UUID(as_uuid=True)


def _when(name: str, **kw) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), **kw)


def upgrade() -> None:
    op.create_table(
        "client_rules",
        sa.Column("id", _UUID, primary_key=True),
        sa.Column("workspace_id", _UUID, sa.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False),
        sa.Column("brand_id", _UUID, sa.ForeignKey("brands.id", ondelete="CASCADE"), nullable=False),
        sa.Column("rule", sa.String(200), nullable=False),
        sa.Column("asked_by_name", sa.String(120), nullable=True),
        sa.Column("asked_on", sa.Date(), nullable=True),
        sa.Column("source_log_id", _UUID, sa.ForeignKey("approval_logs.id", ondelete="SET NULL"), nullable=True),
        sa.Column("source_words", sa.Text(), nullable=True),
        sa.Column("created_by", _UUID, sa.ForeignKey("users.id"), nullable=False),
        sa.Column("updated_by", _UUID, sa.ForeignKey("users.id"), nullable=True),
        _when("created_at", nullable=False, server_default=sa.func.now()),
        _when("updated_at", nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_client_rules_brand_id", "client_rules", ["brand_id"])
    op.create_index("ix_client_rules_source_log_id", "client_rules", ["source_log_id"])
    op.create_table(
        "change_request_texts",
        sa.Column("approval_log_id", _UUID, sa.ForeignKey("approval_logs.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("wording", postgresql.JSONB(), nullable=True),
        _when("hidden_at", nullable=True),
        sa.Column("hidden_by", _UUID, sa.ForeignKey("users.id"), nullable=True),
    )
    features = sa.table("features", sa.column("key"), sa.column("name"), sa.column("description"),
                        sa.column("value_type", postgresql.ENUM(name="feature_value_type", create_type=False)),
                        sa.column("category"), sa.column("global_enabled"), sa.column("is_active"))
    op.bulk_insert(features, [
        {"key": KEY, "name": "Client memory",
         "description": "Beside the caption, show the rules a client's posts must follow and the changes "
                        "they asked for before.",
         "value_type": "boolean", "category": "Approvals", "global_enabled": False, "is_active": True},
    ])
    op.execute(sa.text(
        "INSERT INTO plan_features (plan_id, feature_key, enabled, limit_value) "
        "SELECT id, :key, true, NULL FROM plans ON CONFLICT DO NOTHING"
    ).bindparams(key=KEY))


def downgrade() -> None:
    op.execute(f"DELETE FROM workspace_feature_overrides WHERE feature_key = '{KEY}'")
    op.execute(f"DELETE FROM plan_features WHERE feature_key = '{KEY}'")
    op.execute(f"DELETE FROM features WHERE key = '{KEY}'")
    op.drop_table("change_request_texts")
    op.drop_table("client_rules")
