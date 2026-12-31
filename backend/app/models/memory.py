"""Client memory (0024): what a brand's client has asked for.

Comments are not copied here: they are the `rejected` rows of approval_logs.
Both tables are closed to the staff console's database role on purpose.

Plan: docs/client_memory_plan.md.
"""
import uuid

from sqlalchemy import Column, Date, DateTime, ForeignKey, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB, UUID

from app.db.base import Base

RULE_MAX = 200


class ClientRule(Base):
    """What is always true for this client, written or confirmed by a person."""
    __tablename__ = "client_rules"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    workspace_id = Column(UUID(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False)
    brand_id = Column(UUID(as_uuid=True), ForeignKey("brands.id", ondelete="CASCADE"), nullable=False, index=True)
    rule = Column(String(RULE_MAX), nullable=False)
    asked_by_name = Column(String(120), nullable=True)
    asked_on = Column(Date, nullable=True)
    # The comment it was made from. The link empties when the post is deleted; the words stay.
    source_log_id = Column(UUID(as_uuid=True), ForeignKey("approval_logs.id", ondelete="SET NULL"),
                           nullable=True, index=True)
    source_words = Column(Text, nullable=True)
    created_by = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    updated_by = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())


class ChangeRequestText(Base):
    """The post's words at the moment someone asked for changes, so "remove
    this line" still means something later. Goes with the post."""
    __tablename__ = "change_request_texts"

    approval_log_id = Column(UUID(as_uuid=True), ForeignKey("approval_logs.id", ondelete="CASCADE"), primary_key=True)
    # [{"platforms": [], "text": "..."}]; no platforms = the shared text.
    # NULL = asked before 0024, when the words were not kept.
    wording = Column(JSONB(none_as_null=True), nullable=True)
    # Hidden from the memory only: the approval record is evidence and keeps the comment.
    hidden_at = Column(DateTime(timezone=True), nullable=True)
    hidden_by = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=True)
