"""Which posts contain AI-written text, and from which model.

A post becomes AI-assisted when someone saves text from an AI suggestion into
it: the editor sends the suggestion's `generation_id` with the save. The mark
never goes away (later edits don't undo where the draft came from), and it is
not part of the content fingerprint: it describes the draft's history, not
what was approved. The approval certificate reads it (decision C3).
"""
from datetime import datetime, timezone
from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy import select

from app.models import AIGeneration, AuditAction, Post, User
from app.services.audit import record_audit_event

NOT_USABLE = "That AI suggestion can't be used in this post. Ask the AI writer again."


async def mark_used(db, *, post: Post, workspace_id: UUID, generation_ids: list[UUID] | None,
                    user: User, ip: str | None) -> None:
    """Link completed generations of the same workspace to the post. Caller commits."""
    ids = set(generation_ids or [])
    if not ids:
        return
    rows = (await db.scalars(
        select(AIGeneration).where(AIGeneration.id.in_(ids), AIGeneration.workspace_id == workspace_id,
                                   AIGeneration.status == "completed")
    )).all()
    if len(rows) != len(ids):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, NOT_USABLE)
    now = datetime.now(timezone.utc)
    for row in rows:
        # The first post it went into keeps the link; reusing the same text
        # elsewhere still marks that post AI-assisted.
        if row.post_id is None:
            row.post_id = post.id
        if row.used_at is None:
            row.used_at = now
    first_time = not post.ai_assisted
    post.ai_assisted = True
    if first_time:
        record_audit_event(
            db, action=AuditAction.UPDATE, entity_type="Post", entity_id=post.id, workspace_id=workspace_id,
            user_id=user.id, user_email=user.email, user_name=user.full_name,
            changes={"before": {"ai_assisted": False},
                     "after": {"ai_assisted": True, "models": sorted({r.model for r in rows})}},
            ip_address=ip,
        )


async def used_generations(db, post: Post) -> list[tuple[str, UUID | None]]:
    """(model, user id) of each AI suggestion saved into this post."""
    if not post.ai_assisted:
        return []
    return [tuple(r) for r in (await db.execute(
        select(AIGeneration.model, AIGeneration.user_id)
        .where(AIGeneration.post_id == post.id, AIGeneration.used_at.is_not(None))
    )).all()]


def describe(post: Post, used: list[tuple[str, UUID | None]], names: dict) -> dict | None:
    """For the certificate: AI-assisted or not, the models, and who asked for the text."""
    if not post.ai_assisted:
        return None
    return {
        "models": sorted({model for model, _ in used}),
        "generated_by": sorted({names.get(uid, "A former member") for _, uid in used if uid}),
    }
