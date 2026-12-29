import uuid

from sqlalchemy import BigInteger, Boolean, Column, DateTime, ForeignKey, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import relationship

from app.db.base import Base
from app.models.enums import PlatformRole, ThemePreference, pg_enum


class User(Base):
    __tablename__ = "users"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    email = Column(String(255), unique=True, nullable=False, index=True)
    password_hash = Column(String(255), nullable=False)  # bcrypt, cost 12
    full_name = Column(String(255), nullable=False)
    avatar_url = Column(String(500), nullable=True)
    is_active = Column(Boolean, nullable=False, server_default="true")
    # Platform staff only (product owner's side); NULL for every customer.
    # Granted from the command line / admin panel, never by the customer API.
    platform_role = Column(pg_enum(PlatformRole, "platform_role"), nullable=True)
    last_login_at = Column(DateTime(timezone=True), nullable=True)
    # "Email me about approvals" (0010). In-app notifications are not affected.
    email_notifications = Column(Boolean, nullable=False, server_default="true", default=True)
    # The person proved this address is theirs through an emailed link (0012).
    # Never set by a link staff created: staff see that link.
    email_verified_at = Column(DateTime(timezone=True), nullable=True)
    # Access tokens issued before this moment are refused (0012): a password
    # reset or "sign out everywhere" works at once, not when the token runs out.
    sessions_valid_after = Column(DateTime(timezone=True), nullable=True)
    # When the person ticked "I agree to the Terms and Privacy Policy" while
    # signing up (0013), and which version of the terms that was. NULL for
    # people who joined before 0013 or through a staff setup link.
    terms_accepted_at = Column(DateTime(timezone=True), nullable=True)
    terms_version = Column(String(20), nullable=True)
    # UI preference, restored on every login on any device.
    theme_preference = Column(
        pg_enum(ThemePreference, "theme_preference"), nullable=False,
        default=ThemePreference.DARK, server_default=ThemePreference.DARK.value,
    )
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    workspace_memberships = relationship("WorkspaceMember", back_populates="user", cascade="all, delete-orphan")
    refresh_tokens = relationship("RefreshToken", back_populates="user", cascade="all, delete-orphan")


class RefreshToken(Base):
    """Session store: only the SHA-256 hash of the token is kept.

    The raw refresh token travels exclusively in an HttpOnly cookie —
    never in a JSON body, never readable by JavaScript.
    """
    __tablename__ = "refresh_tokens"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    token_hash = Column(String(64), unique=True, nullable=False, index=True)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    is_revoked = Column(Boolean, nullable=False, server_default="false")
    # Platform staff: this session gave a code from the phone (0022).
    second_step = Column(Boolean, nullable=False, server_default="false", default=False)
    # Session metadata for a future "active sessions" view
    ip_address = Column(String(45), nullable=True)
    user_agent = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    user = relationship("User", back_populates="refresh_tokens")


class StaffSecondStep(Base):
    """The phone and the backup codes of one platform staff login (0022).
    On only when `enabled_at` is set. See app/services/second_step.py."""
    __tablename__ = "staff_second_steps"

    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    secret_encrypted = Column(Text, nullable=True)
    pending_secret_encrypted = Column(Text, nullable=True)   # shown as a QR code, no code given yet
    enabled_at = Column(DateTime(timezone=True), nullable=True)
    last_counter = Column(BigInteger, nullable=False, server_default="0", default=0)
    backup_code_hashes = Column(JSONB, nullable=False, server_default="[]", default=list)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
