"""Team invitations by email.

- workspace_invitations   one row per invitation; only the SHA-256 of the link's
                          secret is stored. At most one open invitation per
                          address and workspace.
- invitation_opt_outs     addresses that asked for no more invitations (a keyed
                          hash, never the address)
- users                   email_verified_at: the person proved the address is
                          theirs through an emailed link.
                          sessions_valid_after: access tokens issued before this
                          moment are refused, so a password reset or "sign out
                          everywhere" works at once.
- omnipost_admin          may list invitations (never the hash) and end sessions

Revision ID: 0012_member_invitations
Revises: 0011_publish_failed_notice
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0012_member_invitations"
down_revision = "0011_publish_failed_notice"
branch_labels = None
depends_on = None

ROLE = "omnipost_admin"
_UUID = postgresql.UUID(as_uuid=True)
_NOW = sa.text("now()")
_NOTIFICATIONS = ("invitation_accepted", "invitation_declined")
_AUDIT = ("INVITE_ACCEPT", "INVITE_DECLINE", "INVITE_CANCEL")

workspace_role = postgresql.ENUM(name="workspace_role", create_type=False)


def upgrade() -> None:
    for value in _NOTIFICATIONS:
        op.execute(f"ALTER TYPE notification_type ADD VALUE IF NOT EXISTS '{value}'")
    for value in _AUDIT:
        op.execute(f"ALTER TYPE audit_action ADD VALUE IF NOT EXISTS '{value}'")

    op.create_table(
        "workspace_invitations",
        sa.Column("id", _UUID, primary_key=True),
        sa.Column("workspace_id", _UUID, sa.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False),
        sa.Column("email", sa.String(255), nullable=False),
        sa.Column("role", workspace_role, nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("invited_by_user_id", _UUID, sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("email_outbox_id", _UUID, sa.ForeignKey("email_outbox.id", ondelete="SET NULL"), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_sent_at", sa.DateTime(timezone=True), nullable=False, server_default=_NOW),
        sa.Column("send_count", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("accepted_by_user_id", _UUID, sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("declined_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=_NOW),
        sa.CheckConstraint("role::text IN ('admin', 'member')", name="ck_invitation_role"),
        sa.CheckConstraint("email = lower(email)", name="ck_invitation_email_lower"),
    )
    op.create_index("ix_workspace_invitations_workspace", "workspace_invitations", ["workspace_id", "created_at"])
    op.create_index(
        "uq_workspace_invitations_open", "workspace_invitations", ["workspace_id", "email"], unique=True,
        postgresql_where=sa.text("accepted_at IS NULL AND declined_at IS NULL AND cancelled_at IS NULL"),
    )
    op.create_table(
        "invitation_opt_outs",
        sa.Column("email_hash", sa.String(64), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=_NOW),
    )
    op.add_column("users", sa.Column("email_verified_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("users", sa.Column("sessions_valid_after", sa.DateTime(timezone=True), nullable=True))

    # It may also void one: when staff remove a person, an unused link must not
    # let them back in.
    op.execute(f"GRANT UPDATE (cancelled_at) ON workspace_invitations TO {ROLE}")
    op.execute("GRANT SELECT (id, workspace_id, email, role, invited_by_user_id, expires_at, last_sent_at, "
               "send_count, accepted_at, declined_at, cancelled_at, created_at) "
               f"ON workspace_invitations TO {ROLE}")
    op.execute(f"GRANT SELECT (email_verified_at), UPDATE (sessions_valid_after) ON users TO {ROLE}")


def downgrade() -> None:
    op.execute(f"REVOKE SELECT (email_verified_at), UPDATE (sessions_valid_after) ON users FROM {ROLE}")
    op.execute(f"REVOKE ALL PRIVILEGES ON workspace_invitations FROM {ROLE}")
    op.drop_column("users", "sessions_valid_after")
    op.drop_column("users", "email_verified_at")
    op.drop_table("invitation_opt_outs")
    op.drop_table("workspace_invitations")
    # PostgreSQL cannot drop an enum value; remove or rename the rows that use it.
    for value in _NOTIFICATIONS:
        op.execute(f"DELETE FROM notifications WHERE type::text = '{value}'")
    for value in _AUDIT:
        op.execute(f"UPDATE audit_events SET action = 'INVITE' WHERE action::text = '{value}'")
