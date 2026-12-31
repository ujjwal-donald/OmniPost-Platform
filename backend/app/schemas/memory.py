"""Client memory: a brand's rules and the changes its client asked for."""
from datetime import date, datetime, timedelta, timezone
from typing import Optional
from uuid import UUID

from pydantic import BaseModel, Field, field_validator

from app.models.memory import RULE_MAX


def _one_line(v: Optional[str]) -> Optional[str]:
    return " ".join(v.split()) if v is not None else None


def _not_ahead(v: Optional[date]) -> Optional[date]:
    # A day of room: it may already be tomorrow where the person is.
    if v and v > datetime.now(timezone.utc).date() + timedelta(days=1):
        raise ValueError("The date can't be in the future")
    return v


class ClientRuleCreate(BaseModel):
    rule: str = Field(..., max_length=RULE_MAX)
    asked_by_name: Optional[str] = Field(None, max_length=120)
    asked_on: Optional[date] = None
    # The comment it is made from: who asked and their words then come from there.
    source_log_id: Optional[UUID] = None

    _day = field_validator("asked_on")(_not_ahead)

    @field_validator("rule")
    @classmethod
    def written(cls, v: str) -> str:
        v = _one_line(v)
        if not v:
            raise ValueError("Write the rule")
        return v

    @field_validator("asked_by_name")
    @classmethod
    def tidy_name(cls, v: Optional[str]) -> Optional[str]:
        return _one_line(v) or None


class ClientRuleUpdate(BaseModel):
    rule: Optional[str] = Field(None, max_length=RULE_MAX)
    asked_by_name: Optional[str] = Field(None, max_length=120)
    asked_on: Optional[date] = None

    _day = field_validator("asked_on")(_not_ahead)

    @field_validator("rule")
    @classmethod
    def written(cls, v: Optional[str]) -> str:
        v = _one_line(v)
        if not v:
            raise ValueError("Write the rule")
        return v

    @field_validator("asked_by_name")
    @classmethod
    def tidy_name(cls, v: Optional[str]) -> Optional[str]:
        return _one_line(v) or None


class ClientRuleResponse(BaseModel):
    id: UUID
    rule: str
    asked_by_name: Optional[str] = None
    asked_on: Optional[date] = None
    source_log_id: Optional[UUID] = None
    source_words: Optional[str] = None
    created_by_name: Optional[str] = None
    created_at: datetime
    can_edit: bool     # the person who added it, managers and the owner


class CommentWording(BaseModel):
    platforms: list[str]   # empty = the shared text
    text: str


class ClientCommentResponse(BaseModel):
    log_id: UUID
    post_id: UUID
    post_title: Optional[str] = None
    words: str
    said_by: Optional[str] = None
    from_client: bool      # False = a manager in the agency
    created_at: datetime
    # What the post said then. None = asked before the app kept it.
    wording: Optional[list[CommentWording]] = None
    has_rule: bool         # someone already made a rule from it


class ClientMemoryResponse(BaseModel):
    rules: list[ClientRuleResponse]
    max_rules: int
    comments: list[ClientCommentResponse]   # the newest few of the last 12 months
    comments_total: int                     # all of them, whatever their age
    can_hide: bool


class ClientCommentListResponse(BaseModel):
    items: list[ClientCommentResponse]
    total: int
    page: int
    limit: int
