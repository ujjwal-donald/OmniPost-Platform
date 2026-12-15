"""AI captions: generation records and the AI-assisted mark on posts.

- ai_generations       one row per call to the AI provider: counts and model only, never text
- posts.ai_assisted    true once AI-written text was saved into the post
- omnipost_admin       may read ai_generations (staff usage and support); it already reads all of posts

Revision ID: 0014_ai_captions
Revises: 0013_website_contact_terms
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0014_ai_captions"
down_revision = "0013_website_contact_terms"
branch_labels = None
depends_on = None

ROLE = "omnipost_admin"
_UUID = postgresql.UUID(as_uuid=True)
_NOW = sa.text("now()")


def upgrade() -> None:
    op.create_table(
        "ai_generations",
        sa.Column("id", _UUID, primary_key=True),
        sa.Column("workspace_id", _UUID, sa.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False),
        sa.Column("brand_id", _UUID, sa.ForeignKey("brands.id", ondelete="SET NULL"), nullable=True),
        sa.Column("user_id", _UUID, sa.ForeignKey("users.id"), nullable=True),
        sa.Column("post_id", _UUID, sa.ForeignKey("posts.id", ondelete="SET NULL"), nullable=True),
        sa.Column("action", sa.String(20), nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default="reserved"),
        sa.Column("model", sa.String(100), nullable=False),
        sa.Column("reserved_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("input_tokens", sa.Integer(), nullable=True),
        sa.Column("output_tokens", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=_NOW),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("action IN ('write', 'rewrite', 'hashtags')", name="ck_ai_generation_action"),
        sa.CheckConstraint("status IN ('reserved', 'completed', 'refused', 'failed')",
                           name="ck_ai_generation_status"),
        sa.CheckConstraint("reserved_tokens >= 0", name="ck_ai_generation_reserved_nonneg"),
    )
    op.create_index("ix_ai_generations_workspace_created", "ai_generations", ["workspace_id", "created_at"])
    op.create_index("ix_ai_generations_post_id", "ai_generations", ["post_id"])
    op.add_column("posts", sa.Column("ai_assisted", sa.Boolean(), nullable=False, server_default=sa.false()))

    op.execute(f"GRANT SELECT ON ai_generations TO {ROLE}")


def downgrade() -> None:
    op.execute(f"REVOKE ALL PRIVILEGES ON ai_generations FROM {ROLE}")
    op.drop_column("posts", "ai_assisted")
    op.drop_index("ix_ai_generations_post_id", table_name="ai_generations")
    op.drop_index("ix_ai_generations_workspace_created", table_name="ai_generations")
    op.drop_table("ai_generations")
