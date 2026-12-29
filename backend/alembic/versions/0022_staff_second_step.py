"""Second step for staff sign-in: a 6-digit code from a phone app.

- staff_second_steps          the key shared with the person's phone (encrypted)
                              and their backup codes (keyed hashes). The staff
                              console's database role can't read either; it can
                              only see that the step is on, and remove it.
- refresh_tokens.second_step  this session passed the second step. Sessions from
                              before have not, so staff set it up at their next visit.

Revision ID: 0022_staff_second_step
Revises: 0021_speed_indexes
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0022_staff_second_step"
down_revision = "0021_speed_indexes"
branch_labels = None
depends_on = None

ROLE = "omnipost_admin"


def upgrade() -> None:
    op.create_table(
        "staff_second_steps",
        sa.Column("user_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="CASCADE"),
                  primary_key=True),
        sa.Column("secret_encrypted", sa.Text(), nullable=True),
        sa.Column("pending_secret_encrypted", sa.Text(), nullable=True),
        sa.Column("enabled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_counter", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("backup_code_hashes", postgresql.JSONB(), nullable=False, server_default="[]"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.add_column("refresh_tokens", sa.Column("second_step", sa.Boolean(), nullable=False, server_default="false"))
    op.execute(f"GRANT SELECT (user_id, enabled_at), DELETE ON staff_second_steps TO {ROLE}")


def downgrade() -> None:
    op.drop_column("refresh_tokens", "second_step")
    op.drop_table("staff_second_steps")
