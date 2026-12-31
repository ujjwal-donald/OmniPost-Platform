"""AI caption writing: one shared path for Write, Rewrite and Hashtags.

Order of every request (docs/post_types_reports_ai_plan.md §4.2):

1. The server has a provider key, the plan includes `ai_captions`, the
   owner hasn't switched AI writing off for the workspace, and the person is
   under the per-minute limit.
2. RESERVE: with the workspace row locked, the tokens this call could use
   at most are checked against the month's allowance and held back in a
   `reserved` row. Two calls at once cannot both squeeze under the limit.
3. Call the provider (no transaction open, no lock held).
4. SETTLE: the row gets the real token counts. Only a completed call counts
   against the allowance: a refusal, a cut-off reply or a provider error
   costs the customer nothing.
5. Check each option against the chosen networks' limits and the brand's
   banned words, and say what is wrong instead of hiding it.

The client's rules (client memory) go with every request while that feature
is on. Whether the text really follows them is not checked here: a person
reads it. A photo that may break a rule is reported, never refused.

Nothing is published or approved here: the text goes into the editor as a
draft, and the normal approval flow applies.
"""
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy import func, select

from app.config import settings
from app.core.rate_limit import _hit
from app.models import AIGeneration, AuditAction, Brand, OperationType, UsageLog, User, Workspace, WorkspaceMember
from app.schemas.schemas import HASHTAG_MAX_COUNT, HASHTAG_MAX_LEN
from app.services import client_memory
from app.services.ai import prompts
from app.services.ai.images import load_post_photos
from app.services.ai.provider import AIProvider, AIUnavailable
from app.services.audit import record_audit_event
from app.services.features import enforce_limit, get_feature, require_feature
from app.services.platform_settings import get_setting
from app.services.publishing.factory import get_adapter

logger = logging.getLogger(__name__)

# A reservation older than this belongs to a request that crashed mid-way:
# it no longer holds back the allowance.
RESERVATION_TTL = timedelta(minutes=10)

NOT_CONFIGURED = "AI writing isn't set up on this server yet."
ALLOWANCE_USED = ("Your workspace has used this month's AI writing allowance. "
                  "It resets on the 1st of next month.")
PERSONAL_USED = ("You've used your own AI writing allowance for this month. "
                 "Ask the workspace owner or a manager for more. It resets on the 1st of next month.")
WORKSPACE_OFF = "The workspace owner has switched AI writing off for this workspace."
PERSONAL_OFF = "AI writing is switched off for you in this workspace. Ask the workspace owner or a manager."
TOO_FAST = "You're asking the AI writer very quickly. Please wait a moment and try again."
NO_OPTIONS = "The AI writer didn't come up with anything usable. Please try again."
FAILED = {
    "refused": ("The AI writer declined this one. Try describing the post differently. "
                "Nothing was taken from your allowance."),
    "truncated": "The AI writer ran out of room. Try a shorter text. Nothing was taken from your allowance.",
    "invalid": "The AI writer's answer came back incomplete. Please try again. Nothing was taken from your allowance.",
}


@dataclass
class Option:
    caption: str | None = None
    hashtags: list[str] = field(default_factory=list)
    cta: str | None = None
    problems: list[str] = field(default_factory=list)


@dataclass
class PhotoWarning:
    """The AI saw something in a photo that may break a client's rule."""
    media_id: UUID
    rule: str
    shows: str


@dataclass
class Outcome:
    generation_id: UUID
    model: str
    options: list[Option]
    rules_followed: int = 0     # how many client rules the AI was given
    photo_warnings: list[PhotoWarning] = field(default_factory=list)


# ── Allowance ──────────────────────────────────────────────────────────
def month_start(now: datetime | None = None) -> datetime:
    now = now or datetime.now(timezone.utc)
    return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def next_month_start(now: datetime | None = None) -> datetime:
    return (month_start(now) + timedelta(days=32)).replace(day=1)


@dataclass
class MonthUsage:
    """One workspace's AI requests this calendar month (UTC), by how they ended."""
    completed: int = 0
    refused: int = 0
    failed: int = 0
    running: int = 0        # reserved, and still within RESERVATION_TTL
    interrupted: int = 0    # reserved, but the request died before it could settle
    tokens_used: int = 0    # completed requests only: nothing else is charged


async def _month_counts(db, key, where, now: datetime) -> dict:
    """This month's requests by how they ended, and charged tokens, grouped by `key`."""
    g = AIGeneration
    live = g.created_at >= now - RESERVATION_TTL
    tokens = func.coalesce(g.input_tokens, 0) + func.coalesce(g.output_tokens, 0)

    def requests(*where):
        return func.count(g.id).filter(*where)

    rows = await db.execute(
        select(key, requests(g.status == "completed"), requests(g.status == "refused"),
               requests(g.status == "failed"), requests(g.status == "reserved", live),
               requests(g.status == "reserved", ~live),
               func.coalesce(func.sum(tokens).filter(g.status == "completed"), 0))
        .where(where, g.created_at >= month_start(now))
        .group_by(key)
    )
    return {k: MonthUsage(*(int(n) for n in counts)) for k, *counts in rows.all()}


async def month_usage(db, workspace_ids: list[UUID], now: datetime | None = None) -> dict[UUID, MonthUsage]:
    """This month's requests and charged tokens for many workspaces in one query."""
    usage = {ws_id: MonthUsage() for ws_id in workspace_ids}
    if workspace_ids:
        g = AIGeneration
        usage.update(await _month_counts(db, g.workspace_id, g.workspace_id.in_(workspace_ids),
                                         now or datetime.now(timezone.utc)))
    return usage


async def people_usage(db, workspace_id: UUID, now: datetime | None = None) -> dict[UUID, MonthUsage]:
    """This month's requests and charged tokens per person in one workspace (absent = none)."""
    g = AIGeneration
    return await _month_counts(db, g.user_id, g.workspace_id == workspace_id, now or datetime.now(timezone.utc))


async def tokens_used(db, workspace_id: UUID, now: datetime | None = None, *, user_id: UUID | None = None) -> int:
    """This month's completed usage plus live reservations: the workspace's, or one person's in it."""
    now = now or datetime.now(timezone.utc)
    g = AIGeneration
    if user_id is None:
        completed = (await month_usage(db, [workspace_id], now))[workspace_id].tokens_used
        mine = g.workspace_id == workspace_id
    else:
        mine = (g.workspace_id == workspace_id) & (g.user_id == user_id)
        completed = (await _month_counts(db, g.workspace_id, mine, now)).get(workspace_id, MonthUsage()).tokens_used
    held = await db.scalar(
        select(func.coalesce(func.sum(g.reserved_tokens), 0))
        .where(mine, g.status == "reserved", g.created_at >= now - RESERVATION_TTL)
    )
    return completed + int(held or 0)


async def personal_limit(db, workspace_id: UUID, user_id: UUID) -> int | None:
    """The person's own monthly token limit in this workspace (None = none of their own)."""
    return await db.scalar(select(WorkspaceMember.ai_tokens_per_month).where(
        WorkspaceMember.workspace_id == workspace_id, WorkspaceMember.user_id == user_id))


async def _workspace_on(db, workspace_id: UUID) -> bool:
    """The owner's switch for the whole workspace."""
    return bool(await db.scalar(select(Workspace.ai_writing_enabled).where(Workspace.id == workspace_id)))


def _used_up(used: int, limit: int | None) -> bool:
    """No room left for even the smallest request (each holds back at least
    its whole answer budget while it runs), not only an allowance at 100%."""
    return limit is not None and limit - used < min(prompts.MAX_TOKENS.values())


async def allowance(db, workspace_id: UUID, user_id: UUID) -> dict:
    """What the app shows: can this person use AI writing here now, and how much is left."""
    feature = await get_feature(db, workspace_id, "ai_captions")
    limit = await get_feature(db, workspace_id, "max_ai_tokens_per_month")
    if not settings.ai_configured:
        reason = "not_configured"
    elif not feature.enabled or not limit.enabled:
        reason = "paused" if "global_off" in (feature.source, limit.source) else "not_in_plan"
    elif not await _workspace_on(db, workspace_id):
        reason = "workspace_off"
    else:
        reason = None
    used = await tokens_used(db, workspace_id)
    tokens_limit = limit.limit if limit.enabled else 0
    if reason is None and _used_up(used, tokens_limit):
        reason = "allowance_used"
    my_limit = await personal_limit(db, workspace_id, user_id)
    my_used = await tokens_used(db, workspace_id, user_id=user_id)
    if reason is None and _used_up(my_used, my_limit):
        reason = "personal_off" if my_limit == 0 else "personal_allowance_used"
    return {
        "available": reason is None,
        "reason": reason,
        "used_tokens": used,
        "limit_tokens": tokens_limit,      # None = unlimited
        "my_used_tokens": my_used,
        "my_limit_tokens": my_limit,       # None = no limit of their own
        "resets_at": next_month_start(),
    }


# ── Checking what came back ────────────────────────────────────────────
def clean_hashtags(tags: list[str]) -> list[str]:
    """The same rules as a saved post: no '#', no spaces, no duplicates, capped."""
    out: list[str] = []
    for tag in tags:
        tag = (tag or "").strip().lstrip("#").strip()
        if not tag or any(ch.isspace() for ch in tag) or len(tag) > HASHTAG_MAX_LEN:
            continue
        if tag.lower() not in {t.lower() for t in out}:
            out.append(tag)
    return out[:HASHTAG_MAX_COUNT]


def problems_for(option: Option, brand: Brand, platforms: list[str], *, hashtags: list[str] | None = None,
                 cta: str | None = None) -> list[str]:
    """Plain-words notes on an option. `hashtags`/`cta` are the post's own,
    for a rewrite that keeps them."""
    found: list[str] = []
    tags = option.hashtags if hashtags is None else hashtags
    action = option.cta if cta is None else cta
    for platform in platforms:
        adapter = get_adapter(platform)
        text = adapter.render_text(option.caption or "", tags, action)
        for problem in adapter.validate_text(text):
            if "limit" in problem:
                found.append(problem.replace(f"the {platform} limit", f"the {platform.capitalize()} limit"))
    words = " ".join(filter(None, [option.caption, action, " ".join(tags)])).lower()
    for term in prompts.banned_terms(brand):
        if term.lower() in words:
            found.append(f"Uses “{term}”, which this brand avoids.")
    return found


_YEAR = re.compile(r"(?<![\d₹.,])\d{4}(?!\d)")
FIRST_YEAR = 2010   # an older one is history ("since 1998"), not a slip


def old_years(option: Option, given: str) -> list[str]:
    """Past years in an option that weren't in what the person gave: usually a
    slip, like #Diwali2024 two years later. Said, not removed: it may be on a photo."""
    given_years = {int(y) for y in _YEAR.findall(given)}
    text = " ".join(filter(None, [option.caption, option.cta, " ".join(option.hashtags)]))
    years = sorted({int(y) for y in _YEAR.findall(text)} - given_years)
    return [f"Mentions the year {y}. Check that it's right."
            for y in years if FIRST_YEAR <= y < datetime.now(timezone.utc).year]


SHOWS_MAX = 80


def photo_warnings(notes, media_ids: list[UUID], rules: list[str]) -> list[PhotoWarning]:
    """Only notes about a photo that was sent and a rule that exists, one per pair."""
    found: dict[tuple[int, int], PhotoWarning] = {}
    for note in notes:
        shows = " ".join(note.shows.split()).strip("\"'“”‘’ ")[:SHOWS_MAX]
        if shows and 1 <= note.photo <= len(media_ids) and 1 <= note.rule <= len(rules):
            found.setdefault((note.photo, note.rule),
                             PhotoWarning(media_ids[note.photo - 1], rules[note.rule - 1], shows))
    return [found[key] for key in sorted(found)]


async def client_rules(db, brand: Brand) -> list[str]:
    if not (await get_feature(db, brand.workspace_id, client_memory.FEATURE)).enabled:
        return []
    return [rule.rule for rule, _saved_by in await client_memory.rules(db, brand.id)]


# ── The shared path ────────────────────────────────────────────────────
async def generate(db, provider: AIProvider | None, *, brand: Brand, user: User, action: str,
                   prompt: str, platforms: list[str], ip: str | None,
                   post_hashtags: list[str] | None = None, post_cta: str | None = None,
                   media_ids: list[UUID] | None = None) -> Outcome:
    if provider is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, NOT_CONFIGURED)
    workspace_id = brand.workspace_id
    await require_feature(db, workspace_id, "ai_captions")
    if not await _workspace_on(db, workspace_id):
        raise HTTPException(status.HTTP_403_FORBIDDEN, WORKSPACE_OFF)

    per_minute = await get_setting(db, "ai_requests_per_minute_per_user")
    try:
        allowed, retry_after = await _hit(f"ai:user:{user.id}", per_minute, 60)
    except Exception:  # noqa: BLE001 — Redis down: the monthly allowance still holds
        allowed, retry_after = True, 0
    if not allowed:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, TOO_FAST, headers={"Retry-After": str(retry_after)})

    # After the cheap checks, before anything is held back: each id must be a
    # photo on this brand's posts (404 otherwise), read from storage.
    photos = await load_post_photos(db, brand, media_ids or [])

    model = await get_setting(db, "ai_model")
    rules = await client_rules(db, brand)
    system = prompts.system_prompt(brand, platforms, rules)
    check_photos = bool(photos and rules)
    if check_photos:
        prompt = f"{prompt}\n\n{prompts.PHOTO_CHECK}"
    max_tokens = prompts.MAX_TOKENS[action]
    # Upper bound: about 2 characters per token for Indian scripts, plus the
    # whole output budget, plus each photo's exact cost.
    reserve = (len(system) + len(prompt)) // 2 + max_tokens + sum(p.tokens for p in photos)

    await enforce_limit(db, workspace_id, "max_ai_tokens_per_month", lambda: tokens_used(db, workspace_id),
                        adding=reserve, message=ALLOWANCE_USED)
    my_limit = await personal_limit(db, workspace_id, user.id)
    if my_limit is not None:
        # Same lock as the workspace check: one person's two calls at once can't both squeeze under.
        await db.execute(select(Workspace.id).where(Workspace.id == workspace_id).with_for_update())
        if my_limit == 0:
            raise HTTPException(status.HTTP_403_FORBIDDEN, PERSONAL_OFF)
        if await tokens_used(db, workspace_id, user_id=user.id) + reserve > my_limit:
            raise HTTPException(status.HTTP_403_FORBIDDEN, PERSONAL_USED)
    row = AIGeneration(workspace_id=workspace_id, brand_id=brand.id, user_id=user.id, action=action,
                       status="reserved", model=model, reserved_tokens=reserve)
    db.add(row)
    await db.commit()   # releases the workspace lock before the slow call

    output = {"write": prompts.CheckedCaptionOptions if check_photos else prompts.CaptionOptions, "rewrite": prompts.RewriteOptions,
              "hashtags": prompts.HashtagSuggestion}[action]
    try:
        result = await provider.generate(model=model, system=system, prompt=prompt, output=output,
                                         max_tokens=max_tokens, effort=prompts.EFFORT, images=photos)
    except AIUnavailable as exc:
        row.status, row.reserved_tokens, row.completed_at = "failed", 0, datetime.now(timezone.utc)
        await db.commit()
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from None

    row.input_tokens, row.output_tokens = result.input_tokens, result.output_tokens
    row.model = result.model or model
    row.reserved_tokens = 0
    row.completed_at = datetime.now(timezone.utc)
    if result.outcome != "ok":
        row.status = "refused" if result.outcome == "refused" else "failed"
        await db.commit()
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, FAILED[result.outcome])

    options = _options(result.data, action)
    for option in options:
        if action == "rewrite":
            option.problems = problems_for(option, brand, platforms, hashtags=post_hashtags, cta=post_cta)
        elif action == "write":
            option.problems = problems_for(option, brand, platforms) + old_years(option, prompt)
    row.status = "completed"
    db.add(UsageLog(workspace_id=workspace_id, user_id=user.id, operation=OperationType.AI_GENERATION,
                    meta={"generation_id": str(row.id), "action": action, "model": row.model,
                          "input_tokens": row.input_tokens, "output_tokens": row.output_tokens,
                          "photos": len(photos)}))
    record_audit_event(
        db, action=AuditAction.CREATE, entity_type="AIGeneration", entity_id=row.id,
        workspace_id=workspace_id, user_id=user.id, user_email=user.email, user_name=user.full_name,
        changes={"after": {"action": action, "model": row.model, "brand_id": str(brand.id),
                           "tokens": row.input_tokens + row.output_tokens,
                           "media_ids": [str(m) for m in media_ids or []]}},
        ip_address=ip,
    )
    await db.commit()
    if not options:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, NO_OPTIONS)
    return Outcome(
        generation_id=row.id, model=row.model, options=options, rules_followed=len(rules),
        photo_warnings=photo_warnings(result.data.photo_notes, media_ids or [], rules) if check_photos else [],
    )


def _options(data, action: str) -> list[Option]:
    if action == "hashtags":
        tags = clean_hashtags(data.hashtags)
        return [Option(hashtags=tags)] if tags else []
    out = []
    for item in data.options[:3]:
        caption = (item.caption or "").strip()
        if not caption:
            continue
        if action == "write":
            cta = (item.cta or "").strip()[:255] or None
            out.append(Option(caption=caption, hashtags=clean_hashtags(item.hashtags), cta=cta))
        else:
            out.append(Option(caption=caption))
    return out
