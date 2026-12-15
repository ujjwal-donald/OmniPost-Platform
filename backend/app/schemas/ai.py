"""Request and response shapes for AI caption writing (/api/v1/.../ai/...)."""
from datetime import datetime
from typing import Literal, Optional
from uuid import UUID

from pydantic import BaseModel, Field, field_validator

from app.models.enums import SocialPlatform

BRIEF_MAX = 2_000          # a few sentences about the post
AI_CAPTION_MAX = 5_000     # longer captions are rewritten in parts, by hand


def _platforms(v: list[str]) -> list[str]:
    allowed = {p.value for p in SocialPlatform}
    out = []
    for p in v:
        p = p.lower().strip()
        if p not in allowed:
            raise ValueError(f"Unknown network '{p}'")
        if p not in out:
            out.append(p)
    return out


def _not_blank(v: str) -> str:
    v = v.strip()
    if not v:
        raise ValueError("Write a few words first")
    return v


class _Targets(BaseModel):
    # The networks the post is for: the text is kept within the strictest limit.
    platforms: list[str] = Field(default_factory=list, max_length=3)

    @field_validator("platforms")
    @classmethod
    def known_platforms(cls, v):
        return _platforms(v)


class AIWriteRequest(_Targets):
    brief: str = Field(..., max_length=BRIEF_MAX)

    @field_validator("brief")
    @classmethod
    def brief_given(cls, v):
        return _not_blank(v)


class AIRewriteRequest(_Targets):
    caption: str = Field(..., max_length=AI_CAPTION_MAX)
    style: Literal["shorter", "friendlier", "more_formal", "brand_language"]
    # The post's own hashtags and call to action, kept as they are: only used
    # to check the rewritten caption still fits each network with them.
    hashtags: list[str] = Field(default_factory=list, max_length=30)
    cta: Optional[str] = Field(None, max_length=255)

    @field_validator("caption")
    @classmethod
    def caption_given(cls, v):
        return _not_blank(v)


class AIHashtagsRequest(_Targets):
    caption: str = Field(..., max_length=AI_CAPTION_MAX)

    @field_validator("caption")
    @classmethod
    def caption_given(cls, v):
        return _not_blank(v)


class AIOption(BaseModel):
    caption: Optional[str] = None
    hashtags: list[str] = []
    cta: Optional[str] = None
    # Plain-words notes: too long for a network, uses a word the brand avoids.
    problems: list[str] = []


class AIResponse(BaseModel):
    # Send this back with the post when you save the text into it
    # (`ai_generation_ids`): that is what marks the post AI-assisted.
    generation_id: UUID
    model: str
    options: list[AIOption]


class AIAllowance(BaseModel):
    available: bool
    # Why not: not_configured | not_in_plan | paused | allowance_used. None when available.
    reason: Optional[str] = None
    used_tokens: int
    limit_tokens: Optional[int] = None   # None = unlimited
    resets_at: datetime
