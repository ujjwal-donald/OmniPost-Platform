import json
from datetime import datetime, timezone
from typing import Literal, Optional
from uuid import UUID

from pydantic import BaseModel, EmailStr, Field, field_validator

from app.models.enums import PlatformRole, SocialPlatform, ThemePreference, WorkspaceRole


# ── Shared limits (mirror the VARCHAR widths in the migration) ────────
NAME_MAX = 255
SHORT_MAX = 100
URL_MAX = 500
CAPTION_MAX = 63_206          # Facebook's limit, the largest of the three platforms
HASHTAG_MAX_COUNT = 30        # Instagram's hard cap
HASHTAG_MAX_LEN = 100


def _reject_null(v, field: str):
    """Optional-for-PATCH fields may be OMITTED but never sent as null —
    the column is NOT NULL and a null would surface as a 500."""
    if v is None:
        raise ValueError(f"{field} cannot be null; omit the field to leave it unchanged")
    return v


class PlatformOverride(BaseModel):
    """Per-platform variant. Any field left out inherits from the post."""
    caption: Optional[str] = Field(None, max_length=CAPTION_MAX)
    hashtags: Optional[list[str]] = None
    cta: Optional[str] = Field(None, max_length=NAME_MAX)
    format: Optional[Literal["feed", "reel", "story"]] = None   # Instagram only; left out = feed

    @field_validator("hashtags")
    @classmethod
    def clean(cls, v):
        return _clean_hashtags(v) if v is not None else v


def _clean_targets(v):
    """platform_targets: {"instagram": {caption?, hashtags?, cta?, format?}, ...}.
    Keys must be known platforms; empty overrides are dropped."""
    if v is None:
        return None
    if not isinstance(v, dict):
        raise ValueError("platform_targets must be an object keyed by platform")
    out = {}
    valid = {p.value for p in SocialPlatform}
    for key, val in v.items():
        if key not in valid:
            raise ValueError(f"Unknown platform '{key}'. Use one of: {', '.join(sorted(valid))}")
        if val is None:
            continue
        # exclude_UNSET, not exclude_none: an explicit null means "clear this
        # field for this platform" and must survive; an omitted field inherits.
        cleaned = PlatformOverride.model_validate(val).model_dump(exclude_unset=True)
        if cleaned.get("format") in ("reel", "story") and key != SocialPlatform.INSTAGRAM.value:
            raise ValueError("Reels and Stories can only be posted to Instagram.")
        if cleaned.get("format") in (None, "feed"):
            cleaned.pop("format", None)  # the default is stored one way, so the content hash is too
        if cleaned:
            out[key] = cleaned
    return out


def _clean_hashtags(v: list[str]) -> list[str]:
    out = []
    for tag in v:
        tag = tag.strip().lstrip("#")
        if not tag:
            continue
        if len(tag) > HASHTAG_MAX_LEN:
            raise ValueError(f"Hashtag too long (max {HASHTAG_MAX_LEN} characters)")
        if any(ch.isspace() for ch in tag):
            raise ValueError(f"Hashtag '{tag}' must not contain spaces")
        out.append(tag)
    if len(out) > HASHTAG_MAX_COUNT:
        raise ValueError(f"At most {HASHTAG_MAX_COUNT} hashtags are allowed")
    return out

GUIDELINES_MAX_BYTES = 20_000  # palette, typography, banned terms: a few KB at most


GUIDELINES_MAX_DEPTH = 8


def _depth(value, level: int = 0) -> int:
    """How deeply lists and objects are nested. Past about 100 levels the
    answer can't be written out any more, and every list with that brand in it
    failed for good. Stops counting one past the limit."""
    if level > GUIDELINES_MAX_DEPTH or not isinstance(value, (dict, list)):
        return level
    inside = value.values() if isinstance(value, dict) else value
    return max((_depth(x, level + 1) for x in inside), default=level)


def _clean_guidelines(v):
    """Brand guidelines are free-form, but keys starting with "_" belong to
    the server (e.g. `_logo_storage_key`, which the logo upload deletes).
    They are dropped from client input, never trusted: a client-chosen key
    would let a member make the server delete any stored file."""
    if v is None:
        return None
    if not isinstance(v, dict):
        raise ValueError("brand_guidelines must be an object")
    out = {k: val for k, val in v.items() if not str(k).startswith("_")}
    if _depth(out) > GUIDELINES_MAX_DEPTH:
        raise ValueError("brand_guidelines is nested too deeply")
    try:
        json.dumps(out, allow_nan=False)
    except ValueError:
        raise ValueError("brand_guidelines contains a number that isn't valid") from None
    if len(json.dumps(out, default=str)) > GUIDELINES_MAX_BYTES:
        raise ValueError(f"brand_guidelines is too large (max {GUIDELINES_MAX_BYTES:,} bytes)")
    return out



# ── Auth ──────────────────────────────────────────────────────────────
# NOTE: refresh tokens NEVER appear in response bodies. They travel in an
# HttpOnly, SameSite=strict cookie set by the auth endpoints.

class RegisterRequest(BaseModel):
    email: EmailStr
    password: str
    full_name: str = Field(..., max_length=NAME_MAX)
    # The "I agree to the Terms and Privacy Policy" box. Signing up without
    # it is refused, and the moment of agreement is stored on the user.
    accept_terms: bool = Field(False, validate_default=True)

    @field_validator("accept_terms")
    @classmethod
    def terms_accepted(cls, v: bool) -> bool:
        if v is not True:
            raise ValueError("Please agree to the Terms of Service and Privacy Policy")
        return v

    @field_validator("password")
    @classmethod
    def password_strength(cls, v: str) -> str:
        if len(v) < 8:
            raise ValueError("Password must be at least 8 characters long")
        if len(v.encode("utf-8")) > 72:
            raise ValueError("Password must be at most 72 bytes")
        return v

    @field_validator("full_name")
    @classmethod
    def name_not_empty(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("Full name cannot be empty")
        return v


class SetPasswordRequest(BaseModel):
    token: str = Field(..., min_length=20, max_length=200)
    password: str

    @field_validator("password")
    @classmethod
    def password_strength(cls, v: str) -> str:
        if len(v) < 8:
            raise ValueError("Password must be at least 8 characters long")
        if len(v.encode("utf-8")) > 72:
            raise ValueError("Password must be at most 72 bytes")
        return v


class ChangePasswordRequest(BaseModel):
    """Signed in: the current password proves it is really them."""
    current_password: str = Field(..., min_length=1, max_length=1000)
    new_password: str

    @field_validator("new_password")
    @classmethod
    def password_strength(cls, v: str) -> str:
        if len(v) < 8:
            raise ValueError("Password must be at least 8 characters long")
        if len(v.encode("utf-8")) > 72:
            raise ValueError("Password must be at most 72 bytes")
        return v


class LoginRequest(BaseModel):
    email: EmailStr
    password: str
    # Platform staff only: from the phone app, or a backup code. Asked for with code "second_step".
    code: Optional[str] = Field(None, max_length=40)


class SecondStepStatus(BaseModel):
    """GET /auth/second-step (platform staff)."""
    enabled_at: Optional[datetime] = None    # None = not set up yet
    passed: bool                             # this session gave a code
    backup_codes_left: int = 0


class SecondStepSetupRequest(BaseModel):
    password: str = Field(..., min_length=1, max_length=1000)
    code: Optional[str] = Field(None, max_length=40)   # needed to replace a phone already set up


class SecondStepSetup(BaseModel):
    secret: str          # to type in when the QR code can't be scanned
    otpauth_url: str     # what the QR code holds


class SecondStepCode(BaseModel):
    code: str = Field(..., min_length=1, max_length=40)


class BackupCodes(BaseModel):
    backup_codes: list[str]   # shown once


class ForgotPasswordRequest(BaseModel):
    email: EmailStr


class UserResponse(BaseModel):
    id: UUID
    email: str
    full_name: str
    avatar_url: Optional[str] = None
    is_active: bool
    theme_preference: ThemePreference
    # "Email me about approvals". In-app notifications are not affected.
    email_notifications: bool = True
    # Platform staff only (`super_admin`); null for every customer. Lets the
    # web app send staff to the admin console after they sign in.
    platform_role: Optional[PlatformRole] = None
    created_at: datetime

    model_config = {"from_attributes": True}


class UserPreferencesUpdate(BaseModel):
    """PATCH /auth/me — the caller's own name and preferences. Omit a field to
    keep it. Never the email: it is the sign-in name and must be proved first."""
    full_name: Optional[str] = Field(None, max_length=NAME_MAX)
    theme_preference: Optional[ThemePreference] = None
    email_notifications: Optional[bool] = None

    model_config = {"extra": "forbid"}

    @field_validator("theme_preference", "email_notifications", "full_name", mode="before")
    @classmethod
    def no_null(cls, v, info):
        return _reject_null(v, info.field_name)

    @field_validator("full_name")
    @classmethod
    def name_not_empty(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("Full name cannot be empty")
        return v


class AuthResponse(BaseModel):
    user: UserResponse
    access_token: str
    token_type: str = "bearer"


class SecondStepEnabled(AuthResponse, BackupCodes):
    """Every other device is signed out; this one carries on."""


class AccessTokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"


# ── Workspaces ────────────────────────────────────────────────────────
class WorkspaceCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=NAME_MAX)

    @field_validator("name")
    @classmethod
    def name_not_blank(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("Workspace name cannot be empty")
        return v


class WorkspaceUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=NAME_MAX)
    # Owner-only. True lets a post's author approve it (one-person business);
    # false enforces author != approver (agency / compliance).
    allow_self_approval: Optional[bool] = None
    # Owner/admin. Default lifetime of client approval links, in minutes;
    # must sit inside the platform range. Send 0 to follow the platform default.
    approval_link_default_minutes: Optional[int] = Field(None, ge=0)
    # Owner/admin. Default approval deadline in hours (inside the platform
    # range). Send 0 to follow the platform default.
    approval_due_default_hours: Optional[int] = Field(None, ge=0)
    # Owner only. Lets anyone holding a certificate number check it at /verify.
    certificate_verification_enabled: Optional[bool] = None
    # Owner/admin. Email deadline reminders to client contacts automatically.
    email_client_reminders: Optional[bool] = None
    # Owner only. False: no one in the workspace can use AI writing.
    ai_writing_enabled: Optional[bool] = None

    @field_validator("name", mode="before")
    @classmethod
    def no_null(cls, v):
        return _reject_null(v, "name")


class WorkspaceResponse(BaseModel):
    id: UUID
    name: str
    slug: str
    owner_id: UUID
    allow_self_approval: bool = True
    approval_link_default_minutes: Optional[int] = None
    approval_due_default_hours: Optional[int] = None
    certificate_verification_enabled: bool = True
    email_client_reminders: bool = False
    ai_writing_enabled: bool = True
    logo_url: Optional[str] = None
    created_at: datetime

    model_config = {"from_attributes": True}


class MemberResponse(BaseModel):
    id: UUID
    user_id: UUID
    role: str
    joined_at: datetime
    email: str
    full_name: str
    avatar_url: Optional[str] = None


class AddMemberRequest(BaseModel):
    email: EmailStr
    role: WorkspaceRole = WorkspaceRole.MEMBER


class MemberRoleUpdate(BaseModel):
    role: WorkspaceRole   # admin | member: the owner role only moves by a transfer


# ── Brands ────────────────────────────────────────────────────────────
class BrandCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=NAME_MAX)
    industry: Optional[str] = Field(None, max_length=SHORT_MAX)
    target_audience: Optional[str] = Field(None, max_length=5_000)
    tone_of_voice: Optional[str] = Field(None, max_length=SHORT_MAX)
    language: str = Field("en", min_length=2, max_length=10)
    logo_url: Optional[str] = Field(None, max_length=URL_MAX)
    brand_guidelines: Optional[dict] = None

    @field_validator("name")
    @classmethod
    def name_not_blank(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("Brand name cannot be empty")
        return v

    @field_validator("brand_guidelines")
    @classmethod
    def clean_guidelines(cls, v):
        return _clean_guidelines(v)


class BrandUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=NAME_MAX)
    industry: Optional[str] = Field(None, max_length=SHORT_MAX)
    target_audience: Optional[str] = Field(None, max_length=5_000)
    tone_of_voice: Optional[str] = Field(None, max_length=SHORT_MAX)
    language: Optional[str] = Field(None, min_length=2, max_length=10)
    logo_url: Optional[str] = Field(None, max_length=URL_MAX)
    brand_guidelines: Optional[dict] = None
    # Approval rules (owner/admin). 0 = follow the workspace default.
    approval_due_hours: Optional[int] = Field(None, ge=0)
    approval_escalate_after_hours: Optional[int] = Field(None, ge=0, le=720)
    approval_release_when_overdue: Optional[bool] = None

    @field_validator("name", "language", "brand_guidelines", "approval_release_when_overdue", mode="before")
    @classmethod
    def no_null(cls, v, info):
        return _reject_null(v, info.field_name)

    @field_validator("brand_guidelines")
    @classmethod
    def clean_guidelines(cls, v):
        return _clean_guidelines(v)


class BrandLogoResponse(BaseModel):
    brand_id: UUID
    logo_url: str


class BrandResponse(BaseModel):
    id: UUID
    workspace_id: UUID
    name: str
    industry: Optional[str] = None
    target_audience: Optional[str] = None
    tone_of_voice: Optional[str] = None
    language: str
    logo_url: Optional[str] = None
    brand_guidelines: Optional[dict] = None
    is_active: bool
    approval_due_hours: Optional[int] = None
    approval_escalate_after_hours: Optional[int] = None
    approval_release_when_overdue: bool = False
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


# ── Posts ─────────────────────────────────────────────────────────────
class PostMediaResponse(BaseModel):
    id: UUID
    media_url: str  # display URL resolved by the storage service
    media_type: str
    sort_order: int
    alt_text: Optional[str] = None
    width: Optional[int] = None
    height: Optional[int] = None
    duration_seconds: Optional[float] = None   # videos


class PostCreate(BaseModel):
    title: Optional[str] = Field(None, max_length=NAME_MAX)
    caption: str = Field("", max_length=CAPTION_MAX)
    hashtags: list[str] = []
    cta: Optional[str] = Field(None, max_length=NAME_MAX)
    platform_targets: Optional[dict] = None
    # AI suggestions whose text is in this save (generation_id from the AI
    # routes): marks the post AI-assisted. Not content, not part of the hash.
    ai_generation_ids: list[UUID] = Field(default_factory=list, max_length=20)

    @field_validator("hashtags")
    @classmethod
    def clean_hashtags(cls, v: list[str]) -> list[str]:
        return _clean_hashtags(v)

    @field_validator("platform_targets")
    @classmethod
    def clean_targets(cls, v):
        return _clean_targets(v)


class PostUpdate(BaseModel):
    title: Optional[str] = Field(None, max_length=NAME_MAX)
    caption: Optional[str] = Field(None, max_length=CAPTION_MAX)
    hashtags: Optional[list[str]] = None
    cta: Optional[str] = Field(None, max_length=NAME_MAX)
    platform_targets: Optional[dict] = None
    ai_generation_ids: Optional[list[UUID]] = Field(None, max_length=20)   # see PostCreate

    @field_validator("caption", "hashtags", "platform_targets", mode="before")
    @classmethod
    def no_null(cls, v, info):
        return _reject_null(v, info.field_name)

    @field_validator("hashtags")
    @classmethod
    def clean_hashtags(cls, v):
        return _clean_hashtags(v) if v is not None else v

    @field_validator("platform_targets")
    @classmethod
    def clean_targets(cls, v):
        return _clean_targets(v)


class PostResponse(BaseModel):
    id: UUID
    brand_id: UUID
    created_by: UUID
    title: Optional[str] = None
    caption: str
    hashtags: list[str]
    cta: Optional[str] = None
    status: str
    content_hash: Optional[str] = None
    version_number: int
    platform_targets: Optional[dict] = None
    scheduled_at: Optional[datetime] = None
    timezone: Optional[str] = None
    published_at: Optional[datetime] = None
    publish_result: Optional[dict] = None
    retry_count: int
    created_at: datetime
    updated_at: datetime
    media: list[PostMediaResponse] = []
    # Who was asked to review (pending posts only): a manager or a client contact.
    assigned_approver_id: Optional[UUID] = None
    assigned_contact_id: Optional[UUID] = None
    assigned_name: Optional[str] = None
    # "Needed by" of the current (or latest) review round; shown while pending.
    approval_due_at: Optional[datetime] = None
    approval_due_tz: Optional[str] = None
    # AI-written text was saved into this post at least once.
    ai_assisted: bool = False


class PostListResponse(BaseModel):
    items: list[PostResponse]
    total: int
    page: int
    limit: int


class HomeBrandCounts(BaseModel):
    scheduled: int = 0
    waiting: int = 0


class HomeResponse(BaseModel):
    """Everything Home shows about posts, in one request."""
    counts: dict[str, int]              # posts per status, plus "overdue"
    brands: dict[UUID, HomeBrandCounts]
    published_times: list[datetime]     # the last 15 days, for the 14-day chart
    recently_published: list[PostResponse]
    pending_approval: list[PostResponse]
    approved: list[PostResponse]
    failed: list[PostResponse]
    partially_published: list[PostResponse]
    upcoming: list[PostResponse]        # the first few of the next 7 days
    upcoming_total: int


class RejectRequest(BaseModel):
    reason: str = Field(..., max_length=2_000)

    @field_validator("reason")
    @classmethod
    def reason_not_empty(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("A rejection reason is required")
        return v


class ApprovalLogResponse(BaseModel):
    id: UUID
    post_id: UUID
    user_id: Optional[UUID] = None          # None: a client (via link) or the system
    approval_link_id: Optional[UUID] = None
    actor_name: Optional[str] = None        # client name / "System"
    action: str
    content_hash_at_action: Optional[str] = None
    rejection_reason: Optional[str] = None
    assigned_user_id: Optional[UUID] = None
    assigned_contact_id: Optional[UUID] = None
    assigned_name: Optional[str] = None
    acted_by_assignee: Optional[bool] = None
    due_at: Optional[datetime] = None       # submitted rows: that round's deadline
    created_at: datetime

    model_config = {"from_attributes": True}

    @property
    def via_link(self) -> bool:
        return self.approval_link_id is not None


# ── Scheduling ────────────────────────────────────────────────────────
class ScheduleRequest(BaseModel):
    scheduled_at: datetime
    timezone: str = Field("UTC", max_length=50)
    social_account_ids: list[UUID] = Field(..., max_length=20)

    @field_validator("scheduled_at")
    @classmethod
    def must_be_aware(cls, v: datetime) -> datetime:
        if v.tzinfo is None:
            raise ValueError("scheduled_at must include a timezone offset (ISO 8601)")
        if not 2000 <= v.year <= 2100:     # the edges of the calendar overflow when the zone is applied
            raise ValueError("scheduled_at is not a usable date")
        return v.astimezone(timezone.utc)

    @field_validator("social_account_ids")
    @classmethod
    def at_least_one(cls, v: list[UUID]) -> list[UUID]:
        if not v:
            raise ValueError("Select at least one social account")
        return v


class RetryRequest(BaseModel):
    """Retry a failed (or partly published) post.

    job_ids: which failed jobs to retry; omitted = every failed job.
    confirm_not_posted: required when any chosen job is needs_review — the
    platform may already have published it, so a human must have checked.
    """
    job_ids: Optional[list[UUID]] = Field(None, max_length=20)
    confirm_not_posted: bool = False


class PublishNowRequest(BaseModel):
    social_account_ids: list[UUID] = Field(..., max_length=20)

    @field_validator("social_account_ids")
    @classmethod
    def at_least_one(cls, v: list[UUID]) -> list[UUID]:
        if not v:
            raise ValueError("Select at least one social account")
        return v


class JobResponse(BaseModel):
    id: UUID
    social_account_id: UUID
    status: str
    error_message: Optional[str] = None
    scheduled_for: Optional[datetime] = None
    processed_at: Optional[datetime] = None
    result: Optional[dict] = None

    model_config = {"from_attributes": True}


class ScheduleResponse(BaseModel):
    post_id: UUID
    scheduled_at: Optional[datetime] = None
    jobs: list[JobResponse]


# ── Social accounts ───────────────────────────────────────────────────
class SocialAccountResponse(BaseModel):
    id: UUID
    workspace_id: UUID
    platform: str
    account_name: str
    account_type: Optional[str] = None
    platform_account_id: str
    is_active: bool
    needs_reauth: bool
    token_expires_at: Optional[datetime] = None
    connected_at: datetime

    model_config = {"from_attributes": True}


class ConnectStartResponse(BaseModel):
    authorization_url: str


# ── Pre-publish validation ────────────────────────────────────────────
class ValidateRequest(BaseModel):
    social_account_ids: list[UUID] = Field(..., min_length=1, max_length=20)


class AccountValidation(BaseModel):
    social_account_id: UUID
    platform: str
    account_name: str
    ok: bool
    errors: list[str] = []
    warnings: list[str] = []
    rendered_text: str  # exactly what the adapter would send
    character_count: int
    character_limit: int


class ValidateResponse(BaseModel):
    post_id: UUID
    ok: bool
    results: list[AccountValidation]


# ── Usage ─────────────────────────────────────────────────────────────
class UsageSummaryResponse(BaseModel):
    workspace_id: UUID
    days: int
    counts: dict[str, int]          # operation -> count (every OperationType present, 0 if none)
    media_bytes: int                # sum of uploaded bytes in the window
    ai_generations: int             # reserved for Phase 2 credits; always 0 in Phase 1


# ── Plan features ─────────────────────────────────────────────────────
class WorkspaceFeature(BaseModel):
    key: str
    name: str
    category: str
    value_type: str                 # boolean | limit
    enabled: bool
    limit: Optional[int] = None     # limit features only; null = unlimited


class WorkspaceFeaturesResponse(BaseModel):
    workspace_id: UUID
    plan_key: str
    plan_name: str
    features: list[WorkspaceFeature]


# ── Media ─────────────────────────────────────────────────────────────
class MediaReorderRequest(BaseModel):
    post_id: UUID
    media_ids: list[UUID] = Field(..., min_length=1, max_length=50)


class MediaUploadResponse(BaseModel):
    id: UUID
    media_url: str
    media_type: str
    metadata: Optional[dict] = None


# ── Calendar ──────────────────────────────────────────────────────────
class CalendarPost(BaseModel):
    id: UUID
    title: Optional[str] = None
    status: str
    scheduled_at: Optional[datetime] = None
    published_at: Optional[datetime] = None
    brand_id: UUID


# ── Templates ─────────────────────────────────────────────────────────
class CaptionTemplateResponse(BaseModel):
    id: UUID
    industry: str
    category: str
    title: str
    template_text: str
    suggested_hashtags: list[str] = []
    suggested_cta: Optional[str] = None
    is_active: bool

    model_config = {"from_attributes": True}


class CaptionTemplateListResponse(BaseModel):
    items: list[CaptionTemplateResponse]
    total: int
    industries: list[str] = []
    categories: list[str] = []


# ── Common ────────────────────────────────────────────────────────────
class MessageResponse(BaseModel):
    message: str
