"""AI writing: the workspace owner's on/off switch.

- workspaces.ai_writing_enabled   false = no one in this workspace can use the AI
                                  writer, whatever the plan includes. On for every
                                  workspace that exists today, so nothing changes
                                  until an owner switches it off.

Revision ID: 0016_ai_workspace_switch
Revises: 0015_ai_member_limits
"""
import sqlalchemy as sa
from alembic import op

revision = "0016_ai_workspace_switch"
down_revision = "0015_ai_member_limits"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("workspaces", sa.Column("ai_writing_enabled", sa.Boolean(), nullable=False,
                                          server_default=sa.true()))


def downgrade() -> None:
    op.drop_column("workspaces", "ai_writing_enabled")
