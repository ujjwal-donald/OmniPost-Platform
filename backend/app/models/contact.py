"""Messages sent through the public website's contact form (0013)."""
import uuid

from sqlalchemy import CheckConstraint, Column, DateTime, Index, String, Text, func
from sqlalchemy.dialects.postgresql import UUID

from app.db.base import Base


class ContactRequest(Base):
    """One message from the website: a question or an early-access request.
    Nobody is signed in, so nothing here links to a user or workspace."""
    __tablename__ = "contact_requests"
    __table_args__ = (
        CheckConstraint("kind IN ('contact', 'early_access')", name="ck_contact_request_kind"),
        CheckConstraint("email = lower(email)", name="ck_contact_request_email_lower"),
        Index("ix_contact_requests_created", "created_at"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    kind = Column(String(20), nullable=False)
    name = Column(String(120), nullable=False)
    email = Column(String(254), nullable=False)
    company = Column(String(160), nullable=True)
    message = Column(Text, nullable=False)
    # For abuse handling only; see the website's Privacy Policy.
    ip_address = Column(String(45), nullable=True)
    handled_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
