import uuid

from sqlalchemy import (
    Boolean, CheckConstraint, Column, DateTime, ForeignKey, Integer, String, Text,
    UniqueConstraint, func,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship

from app.db.base import Base
from app.models.enums import WorkspaceRole, WorkspaceStatus, pg_enum


class Workspace(Base):
    """Root multi-tenancy partition — every customer asset is siloed here."""
    __tablename__ = "workspaces"
    __table_args__ = (
        CheckConstraint(
            "NOT (status = 'suspended' AND suspended_reason IS NULL)",
            name="ck_suspended_requires_reason",
        ),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name = Column(String(255), nullable=False)
    slug = Column(String(100), unique=True, nullable=False, index=True)
    owner_id = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    # True: a post's author may approve it (one-person business, demo).
    # False: author != approver is enforced (agency / compliance).
    # Turned off automatically when the second member joins; owner can toggle.
    allow_self_approval = Column(Boolean, nullable=False, server_default="true")
    # Billing plan — decides which features and limits the workspace gets.
    plan_id = Column(UUID(as_uuid=True), ForeignKey("plans.id"), nullable=False, index=True)
    # Set by platform staff. Suspended = members can read, nothing can be
    # written or published.
    status = Column(pg_enum(WorkspaceStatus, "workspace_status"), nullable=False,
                    default=WorkspaceStatus.ACTIVE, server_default=WorkspaceStatus.ACTIVE.value)
    suspended_at = Column(DateTime(timezone=True), nullable=True)
    suspended_reason = Column(Text, nullable=True)
    # Agency's default client-link lifetime in minutes. NULL = platform
    # default. Always clamped into the platform min/max when a link is made.
    approval_link_default_minutes = Column(Integer, nullable=True)
    # Approval deadlines & certificates (0009). NULL = the platform default.
    approval_due_default_hours = Column(Integer, nullable=True)
    certificate_verification_enabled = Column(Boolean, nullable=False, server_default="true", default=True)
    # Email deadline reminders to client contacts automatically (0010). Off
    # until the agency decides we may write to its clients.
    email_client_reminders = Column(Boolean, nullable=False, server_default="false", default=False)
    # AI writing for the whole workspace (0016). The owner's switch: off means
    # no one here can ask the AI writer, whatever the plan includes.
    ai_writing_enabled = Column(Boolean, nullable=False, server_default="true", default=True)
    # The agency's own logo, shown on client reports (0017). A storage key.
    logo_storage_key = Column(String(500), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    members = relationship("WorkspaceMember", back_populates="workspace", cascade="all, delete-orphan")
    brands = relationship("Brand", back_populates="workspace", cascade="all, delete-orphan")
    social_accounts = relationship("SocialAccount", back_populates="workspace", cascade="all, delete-orphan")

    @property
    def logo_url(self) -> str | None:
        """A working link to the logo, made each time it is shown."""
        from app.services.storage import get_storage  # local import: models load before services
        return get_storage().display_url(self.logo_storage_key) if self.logo_storage_key else None


class WorkspaceMember(Base):
    __tablename__ = "workspace_members"
    __table_args__ = (
        UniqueConstraint("workspace_id", "user_id", name="uq_workspace_member"),
        CheckConstraint("ai_tokens_per_month IS NULL OR ai_tokens_per_month >= 0",
                        name="ck_workspace_member_ai_tokens_nonneg"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    workspace_id = Column(UUID(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    role = Column(pg_enum(WorkspaceRole, "workspace_role"), nullable=False, default=WorkspaceRole.MEMBER)
    joined_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    # AI writing tokens this person may use per calendar month (0015). NULL = no
    # limit of their own, only the workspace's allowance; 0 = no AI writing.
    ai_tokens_per_month = Column(Integer, nullable=True)

    workspace = relationship("Workspace", back_populates="members")
    user = relationship("User", back_populates="workspace_memberships")
