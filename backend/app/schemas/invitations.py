"""Schemas for team invitations."""
from datetime import datetime
from typing import Literal, Optional
from uuid import UUID

from pydantic import BaseModel, EmailStr, Field, field_validator

from app.models import WorkspaceRole
from app.schemas.schemas import RegisterRequest


class InvitationCreate(BaseModel):
    email: EmailStr = Field(..., max_length=255)
    role: WorkspaceRole = WorkspaceRole.MEMBER

    @field_validator("email")
    @classmethod
    def lower(cls, v: str) -> str:
        return v.strip().lower()


class InvitationRow(BaseModel):
    id: UUID
    email: str
    role: str
    invited_by: Optional[str] = None
    status: Literal["waiting", "expired", "declined"]
    delivery: Literal["sending", "sent", "failed"]
    expires_at: datetime
    last_sent_at: datetime
    can_manage: bool   # may the caller resend or cancel it?


class InvitationList(BaseModel):
    email_enabled: bool       # can this server send email at all?
    direct_add_allowed: bool  # the older "add an existing login at once"
    expires_in_hours: int
    items: list[InvitationRow]


# ── The person who was invited (no login needed) ──────────────────────
class InvitationToken(BaseModel):
    token: str = Field(..., min_length=20, max_length=200)


class InvitationView(BaseModel):
    workspace_name: str
    role: str
    invited_by: Optional[str] = None
    email: str
    account: Literal["new", "existing"]
    expires_at: datetime


class InvitationJoin(RegisterRequest):
    """A new person: the address comes from the invitation, never from here."""
    email: Optional[EmailStr] = None   # ignored
    token: str = Field(..., min_length=20, max_length=200)


class InvitationDecline(InvitationToken):
    stop: bool = False   # "and don't invite this address again"


class InvitationJoined(BaseModel):
    workspace_id: UUID
    workspace_name: str
