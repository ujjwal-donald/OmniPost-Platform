"""Team invitations by email (migration 0012)."""
import uuid

from sqlalchemy import CheckConstraint, Column, DateTime, ForeignKey, Index, Integer, String, func, text
from sqlalchemy.dialects.postgresql import UUID

from app.db.base import Base
from app.models.enums import WorkspaceRole, pg_enum


class WorkspaceInvitation(Base):
    """One invitation to join a workspace. The emailed link's secret is never
    stored, only its SHA-256. Open = not accepted, declined or cancelled; an
    expired one stays open until it is sent again or cancelled."""
    __tablename__ = "workspace_invitations"
    __table_args__ = (
        CheckConstraint("role::text IN ('admin', 'member')", name="ck_invitation_role"),
        CheckConstraint("email = lower(email)", name="ck_invitation_email_lower"),
        Index("ix_workspace_invitations_workspace", "workspace_id", "created_at"),
        Index("uq_workspace_invitations_open", "workspace_id", "email", unique=True,
              postgresql_where=text("accepted_at IS NULL AND declined_at IS NULL AND cancelled_at IS NULL")),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    workspace_id = Column(UUID(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False)
    email = Column(String(255), nullable=False)
    role = Column(pg_enum(WorkspaceRole, "workspace_role"), nullable=False)
    token_hash = Column(String(64), nullable=False, unique=True)
    invited_by_user_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    email_outbox_id = Column(UUID(as_uuid=True), ForeignKey("email_outbox.id", ondelete="SET NULL"), nullable=True)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    last_sent_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    send_count = Column(Integer, nullable=False, server_default="1", default=1)
    accepted_at = Column(DateTime(timezone=True), nullable=True)
    accepted_by_user_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    declined_at = Column(DateTime(timezone=True), nullable=True)
    cancelled_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())


class InvitationOptOut(Base):
    """An address that wants no more invitations, as a keyed hash."""
    __tablename__ = "invitation_opt_outs"

    email_hash = Column(String(64), primary_key=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
