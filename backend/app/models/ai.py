"""AI caption generations (0014).

One row per call to the AI provider. Only counts and the model are stored:
never the brief, the caption sent for rewriting or the text that came back,
following the rule for publish_jobs.result. The row is three things at once:

- the allowance meter: a `reserved` row holds back tokens while the call
  runs, and `completed` rows hold the real usage the provider reported;
- the provenance record: when a person puts the text into a post and saves
  it, the row gets that post and `used_at`, and the post is AI-assisted;
- the audit of AI use per workspace and person, for staff.
"""
import uuid

from sqlalchemy import CheckConstraint, Column, DateTime, ForeignKey, Index, Integer, String, func
from sqlalchemy.dialects.postgresql import UUID

from app.db.base import Base

AI_ACTIONS = ("write", "rewrite", "hashtags")
AI_STATUSES = ("reserved", "completed", "refused", "failed")


class AIGeneration(Base):
    __tablename__ = "ai_generations"
    __table_args__ = (
        CheckConstraint("action IN ('write', 'rewrite', 'hashtags')", name="ck_ai_generation_action"),
        CheckConstraint("status IN ('reserved', 'completed', 'refused', 'failed')", name="ck_ai_generation_status"),
        CheckConstraint("reserved_tokens >= 0", name="ck_ai_generation_reserved_nonneg"),
        Index("ix_ai_generations_workspace_created", "workspace_id", "created_at"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    workspace_id = Column(UUID(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False)
    brand_id = Column(UUID(as_uuid=True), ForeignKey("brands.id", ondelete="SET NULL"), nullable=True)
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=True)
    # The post the text went into, once someone saved it there.
    post_id = Column(UUID(as_uuid=True), ForeignKey("posts.id", ondelete="SET NULL"), nullable=True, index=True)
    action = Column(String(20), nullable=False)
    status = Column(String(20), nullable=False, default="reserved")
    model = Column(String(100), nullable=False)
    # Held back from the monthly allowance while the call runs.
    reserved_tokens = Column(Integer, nullable=False, default=0)
    # What the provider reported (NULL until the call ends).
    input_tokens = Column(Integer, nullable=True)
    output_tokens = Column(Integer, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    completed_at = Column(DateTime(timezone=True), nullable=True)
    used_at = Column(DateTime(timezone=True), nullable=True)
