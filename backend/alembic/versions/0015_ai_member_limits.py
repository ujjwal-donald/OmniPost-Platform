"""AI writing: a monthly token limit per person.

- workspace_members.ai_tokens_per_month   the most AI tokens this person may use in a
                                          calendar month. NULL = no limit of their own
                                          (only the workspace's allowance); 0 = no AI.
- omnipost_admin                          already reads all of workspace_members, so staff
                                          see the limit; it cannot change it (UPDATE is on
                                          `role` only)

Revision ID: 0015_ai_member_limits
Revises: 0014_ai_captions
"""
import sqlalchemy as sa
from alembic import op

revision = "0015_ai_member_limits"
down_revision = "0014_ai_captions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("workspace_members", sa.Column("ai_tokens_per_month", sa.Integer(), nullable=True))
    op.create_check_constraint("ck_workspace_member_ai_tokens_nonneg", "workspace_members",
                               "ai_tokens_per_month IS NULL OR ai_tokens_per_month >= 0")


def downgrade() -> None:
    op.drop_constraint("ck_workspace_member_ai_tokens_nonneg", "workspace_members", type_="check")
    op.drop_column("workspace_members", "ai_tokens_per_month")
