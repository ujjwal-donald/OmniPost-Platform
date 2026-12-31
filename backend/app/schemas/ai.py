"""Request and response shapes for AI caption writing (/api/v1/.../ai/...)."""
from datetime import datetime
from typing import Literal, Optional
from uuid import UUID

from pydantic import BaseModel, Field, field_validator, model_validator

from app.models.enums import SocialPlatform
from app.services.ai.images import AI_MAX_PHOTOS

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
    # A brief, the post's photos, or both. Photos are ids of the brand's own
    # post media; the server reads the files itself.
    brief: str = Field("", max_length=BRIEF_MAX)
    media_ids: list[UUID] = Field(default_factory=list, max_length=AI_MAX_PHOTOS)

    @field_validator("brief")
    @classmethod
    def brief_trimmed(cls, v):
        return v.strip()

    @field_validator("media_ids")
    @classmethod
    def no_repeats(cls, v):
        return list(dict.fromkeys(v))

    @model_validator(mode="after")
    def something_to_write_from(self):
        if not self.brief and not self.media_ids:
            raise ValueError("Write a few words or pick a photo first")
        return self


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


class AIPhotoWarning(BaseModel):
    """Something in a photo may break one of the client's rules. A person decides."""
    media_id: UUID
    rule: str
    shows: str


class AIResponse(BaseModel):
    # Send this back with the post when you save the text into it
    # (`ai_generation_ids`): that is what marks the post AI-assisted.
    generation_id: UUID
    model: str
    options: list[AIOption]
    rules_followed: int = 0     # how many of the client's rules the AI was given
    photo_warnings: list[AIPhotoWarning] = []


class AIAllowance(BaseModel):
    available: bool
    # Why not: not_configured | not_in_plan | paused | workspace_off (the owner's switch)
    # | allowance_used (the workspace's)
    # | personal_allowance_used | personal_off (the caller's own limit). None when available.
    reason: Optional[str] = None
    used_tokens: int                     # the workspace's, this month
    limit_tokens: Optional[int] = None   # None = unlimited
    my_used_tokens: int                  # the caller's own, this month
    my_limit_tokens: Optional[int] = None  # None = no limit of their own; 0 = no AI for them
    resets_at: datetime


# A personal limit below this could never fit one request (each holds back
# up to about 6,000 tokens while it runs), so it would only confuse.
PERSONAL_LIMIT_MIN = 10_000
PERSONAL_LIMIT_MAX = 1_000_000_000


class AIPersonalLimit(BaseModel):
    # None = no limit of their own (only the workspace's); 0 = no AI writing for them.
    tokens_per_month: Optional[int] = Field(..., ge=0, le=PERSONAL_LIMIT_MAX)

    @field_validator("tokens_per_month")
    @classmethod
    def usable(cls, v):
        if v is not None and 0 < v < PERSONAL_LIMIT_MIN:
            raise ValueError(f"Use 0 to switch AI off for this person, or at least {PERSONAL_LIMIT_MIN:,} tokens")
        return v


class AIPersonUsage(BaseModel):
    """One team member's AI writing this month. Counts only, never text."""
    user_id: UUID
    full_name: str
    email: str
    role: str
    completed: int
    refused: int
    failed: int
    tokens_used: int                       # completed requests only
    limit_tokens: Optional[int] = None     # their own limit; None = none, 0 = AI off for them


class AIPeopleUsage(BaseModel):
    workspace_used_tokens: int
    workspace_limit_tokens: Optional[int] = None   # None = unlimited
    resets_at: datetime
    people: list[AIPersonUsage]
