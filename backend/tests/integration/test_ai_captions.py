"""AI caption writing against the real API and database, with a fake AI
provider (no network, no cost): plan and tenancy rules, the monthly
allowance, refusals, and the AI-assisted mark on posts and certificates."""
import csv
import io

import pytest

from app.services.ai import prompts
from app.services.ai.provider import AIResult, AIUnavailable

from .conftest import register
from .test_admin_api import ADMIN, admin  # noqa: F401 (fixture)
from .test_client_approvals import API, _set_setting
from .test_plan_features import assert_blocked, new_brand, set_override, set_plan

pytestmark = pytest.mark.integration

AI_FEATURES = "('ai_captions', 'max_ai_tokens_per_month')"


class FakeAI:
    """Stands in for the provider: records each call and answers as told."""

    def __init__(self):
        self.calls: list[dict] = []
        self.outcome = "ok"
        self.error: Exception | None = None
        self.tokens = (300, 200)
        self.options = [
            {"caption": "Rain outside, cardamom inside. Our monsoon menu lands Friday.",
             "hashtags": ["#MonsoonMenu", "Pune Cafes", "AuraCoffee"], "cta": "Reserve a table"},
            {"caption": "The cheapest chai in town is back.", "hashtags": ["Chai"], "cta": "Visit us"},
            {"caption": "x" * 2_300, "hashtags": [], "cta": ""},
        ]
        self.hashtags = ["Coffee", "#Pune", "Coffee"]
        self.photo_notes: list[dict] = []

    async def generate(self, *, model, system, prompt, output, max_tokens, effort, images=()):
        self.calls.append(dict(model=model, system=system, prompt=prompt, output=output,
                               max_tokens=max_tokens, effort=effort, images=list(images)))
        if self.error:
            raise self.error
        result = AIResult(outcome=self.outcome, data=None, model=model,
                          input_tokens=self.tokens[0], output_tokens=self.tokens[1])
        if self.outcome != "ok":
            return result
        if output is prompts.HashtagSuggestion:
            result.data = output(hashtags=self.hashtags)
        elif output is prompts.RewriteOptions:
            result.data = output(options=[{"caption": o["caption"]} for o in self.options])
        elif output is prompts.CheckedCaptionOptions:
            result.data = output(options=self.options, photo_notes=self.photo_notes)
        else:
            result.data = output(options=self.options)
        return result


@pytest.fixture()
def ai(database, db_exec, monkeypatch):
    from app.config import settings
    from app.main import app
    from app.services.ai.provider import get_ai_provider

    fake = FakeAI()
    app.dependency_overrides[get_ai_provider] = lambda: fake
    monkeypatch.setattr(settings, "ANTHROPIC_API_KEY", "test-key")
    db_exec(f"UPDATE features SET global_enabled = true WHERE key IN {AI_FEATURES}")
    yield fake
    app.dependency_overrides.pop(get_ai_provider, None)
    db_exec(f"UPDATE features SET global_enabled = false WHERE key IN {AI_FEATURES}")
    _set_setting(db_exec, "ai_requests_per_minute_per_user", 6)


def team(api, db_exec, plan="founding"):
    owner = register(api, "Priya Sharma")
    set_plan(db_exec, owner, plan)
    brand = new_brand(api, owner, "Aura Coffee").json()
    r = api.patch(f"{API}/brands/{brand['id']}", headers=owner.headers, json={
        "industry": "restaurant", "tone_of_voice": "warm", "target_audience": "Office workers in Pune",
        "brand_guidelines": {"banned_terms": ["cheapest"]}})
    assert r.status_code == 200, r.text
    return owner, brand["id"]


def write(api, actor, brand_id, brief="Monsoon menu, launches Friday", platforms=("instagram", "facebook")):
    return api.post(f"{API}/brands/{brand_id}/ai/captions", headers=actor.headers,
                    json={"brief": brief, "platforms": list(platforms)})


def allowance(api, actor):
    r = api.get(f"{API}/workspaces/{actor.workspace_id}/ai/allowance", headers=actor.headers)
    assert r.status_code == 200, r.text
    return r.json()


def generations(db_exec, actor):
    return db_exec("SELECT action, status, model, input_tokens, output_tokens, reserved_tokens, post_id, used_at "
                   "FROM ai_generations WHERE workspace_id = :ws ORDER BY created_at", ws=actor.workspace_id).all()


# ── Writing ────────────────────────────────────────────────────────────
def test_write_gives_three_checked_options_and_counts_the_tokens(api, db_exec, ai):
    owner, brand_id = team(api, db_exec)
    r = write(api, owner, brand_id)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["model"] == "claude-sonnet-5-5" and len(body["options"]) == 3
    first, cheap, long = body["options"]
    assert first["hashtags"] == ["MonsoonMenu", "AuraCoffee"]       # "#" stripped, "Pune Cafes" dropped
    assert first["problems"] == [] and first["cta"] == "Reserve a table"
    assert cheap["problems"] == ["Uses “cheapest”, which this brand avoids."]
    assert any("Instagram limit" in p for p in long["problems"]) and long["cta"] is None

    call = ai.calls[0]
    assert call["effort"] == "low" and call["output"] is prompts.CaptionOptions
    assert "Aura Coffee" in call["system"] and "Never use these words or phrases: cheapest" in call["system"]
    assert "<brief>\nMonsoon menu, launches Friday\n</brief>" in call["prompt"]

    (row,) = generations(db_exec, owner)
    assert (row.action, row.status, row.input_tokens, row.output_tokens, row.reserved_tokens) == \
        ("write", "completed", 300, 200, 0)
    assert allowance(api, owner)["used_tokens"] == 500
    usage = api.get(f"{API}/workspaces/{owner.workspace_id}/usage", headers=owner.headers).json()
    assert usage["ai_generations"] == 1
    assert db_exec("SELECT count(*) FROM audit_events WHERE workspace_id = :ws AND entity_type = 'AIGeneration'",
                   ws=owner.workspace_id).scalar() == 1


def test_the_model_comes_from_the_platform_setting(api, db_exec, ai):
    owner, brand_id = team(api, db_exec)
    db_exec("INSERT INTO platform_settings (key, value, value_type, description) "
            "VALUES ('ai_model', to_jsonb(CAST('claude-haiku-5-5' AS text)), 'string', '') "
            "ON CONFLICT (key) DO UPDATE SET value = to_jsonb(CAST('claude-haiku-5-5' AS text))")
    try:
        assert write(api, owner, brand_id).json()["model"] == "claude-haiku-5-5"
    finally:
        db_exec("DELETE FROM platform_settings WHERE key = 'ai_model'")


def test_rewrite_keeps_the_posts_hashtags_and_checks_the_fit_with_them(api, db_exec, ai):
    owner, brand_id = team(api, db_exec)
    r = api.post(f"{API}/brands/{brand_id}/ai/rewrite", headers=owner.headers, json={
        "caption": "Our monsoon menu is here", "style": "shorter", "platforms": ["instagram"],
        "hashtags": ["Monsoon"], "cta": "Book now"})
    assert r.status_code == 200, r.text
    options = r.json()["options"]
    assert [o["hashtags"] for o in options] == [[], [], []] and options[0]["caption"].startswith("Rain outside")
    assert "Instagram limit" in options[2]["problems"][0]
    assert "<caption>\nOur monsoon menu is here\n</caption>" in ai.calls[0]["prompt"]
    assert api.post(f"{API}/brands/{brand_id}/ai/rewrite", headers=owner.headers,
                    json={"caption": "x", "style": "louder"}).status_code == 422


def test_hashtags_come_back_as_one_clean_list(api, db_exec, ai):
    owner, brand_id = team(api, db_exec)
    r = api.post(f"{API}/brands/{brand_id}/ai/hashtags", headers=owner.headers, json={"caption": "Fresh coffee"})
    assert r.status_code == 200, r.text
    assert r.json()["options"] == [{"caption": None, "hashtags": ["Coffee", "Pune"], "cta": None, "problems": []}]


def test_blank_or_huge_input_is_refused_before_any_call(api, db_exec, ai):
    owner, brand_id = team(api, db_exec)
    assert write(api, owner, brand_id, brief="   ").status_code == 422
    assert write(api, owner, brand_id, brief="x" * 2_001).status_code == 422
    assert write(api, owner, brand_id, platforms=["tiktok"]).status_code == 422
    assert ai.calls == []


def test_words_to_avoid_set_when_the_brand_is_created_reach_the_prompt(api, db_exec, ai):
    owner, _ = team(api, db_exec)
    r = api.post(f"{API}/workspaces/{owner.workspace_id}/brands", headers=owner.headers, json={
        "name": "Aura Tea", "brand_guidelines": {"banned_terms": ["cheapest", "best in town"]}})
    assert r.status_code == 201, r.text
    body = write(api, owner, r.json()["id"]).json()
    assert body["options"][1]["problems"] == ["Uses “cheapest”, which this brand avoids."]
    assert "Never use these words or phrases: cheapest, best in town" in ai.calls[0]["system"]


# ── Writing from the post's photos ─────────────────────────────────────
def photo_on_a_post(api, actor, brand_id, size=(3000, 2000)) -> str:
    from .test_media_display_copy import jpeg

    post = api.post(f"{API}/brands/{brand_id}/posts", headers=actor.headers, json={"caption": "Draft"}).json()
    r = api.post(f"{API}/media/upload", data={"post_id": post["id"]}, files={"file": ("p.jpg", jpeg(size))},
                 headers=actor.headers)
    assert r.status_code == 201, r.text
    return r.json()["id"]


def write_from(api, actor, brand_id, media_ids, brief=""):
    return api.post(f"{API}/brands/{brand_id}/ai/captions", headers=actor.headers,
                    json={"brief": brief, "media_ids": media_ids, "platforms": ["instagram"]})


def test_photos_alone_are_enough_and_are_sent_small(api, db_exec, ai):
    owner, brand_id = team(api, db_exec)
    photo = photo_on_a_post(api, owner, brand_id)
    r = write_from(api, owner, brand_id, [photo])
    assert r.status_code == 200, r.text
    assert len(r.json()["options"]) == 3

    (call,) = ai.calls
    (sent,) = call["images"]
    assert (sent.width, sent.height, sent.media_type) == (1280, 854, "image/jpeg")   # from the 1600px screen copy
    assert "photo above is" in call["prompt"] and "<brief>" not in call["prompt"]
    assert "Never name a person" in call["prompt"]
    meta = db_exec("SELECT metadata FROM usage_logs WHERE workspace_id = :ws AND operation = 'ai_generation'",
                   ws=owner.workspace_id).scalar_one()
    assert meta["photos"] == 1


def test_photos_and_a_brief_go_together(api, db_exec, ai):
    owner, brand_id = team(api, db_exec)
    photos = [photo_on_a_post(api, owner, brand_id), photo_on_a_post(api, owner, brand_id, (800, 600))]
    assert write_from(api, owner, brand_id, photos, brief="New stock, 20% off till Sunday").status_code == 200
    call = ai.calls[0]
    assert [(i.width, i.height) for i in call["images"]] == [(1280, 854), (800, 600)]   # in the order asked
    assert "2 photos above are" in call["prompt"]
    assert "<brief>\nNew stock, 20% off till Sunday\n</brief>" in call["prompt"]


def test_each_photo_is_held_back_from_the_allowance_before_the_call(api, db_exec, ai):
    owner, brand_id = team(api, db_exec, plan="pro")
    photos = [photo_on_a_post(api, owner, brand_id) for _ in range(3)]
    # Room for a text request (about 4,500 tokens held), not for one with three photos (+ about 4,300).
    set_override(db_exec, owner, "max_ai_tokens_per_month", limit=7_000)
    assert_blocked(write_from(api, owner, brand_id, photos), "limit_reached", "max_ai_tokens_per_month")
    assert ai.calls == []
    assert write(api, owner, brand_id).status_code == 200


def test_another_brands_or_workspaces_photo_is_404_and_costs_nothing(api, db_exec, ai):
    owner, brand_id = team(api, db_exec)
    other_brand = new_brand(api, owner, "Aura Tea").json()["id"]
    same_workspace = photo_on_a_post(api, owner, other_brand)
    stranger, stranger_brand = team(api, db_exec)
    theirs = photo_on_a_post(api, stranger, stranger_brand)
    for bad in (same_workspace, theirs, "00000000-0000-0000-0000-000000000000"):
        r = write_from(api, owner, brand_id, [bad])
        assert r.status_code == 404 and "isn't on a post of this brand" in r.json()["detail"]
    # Mixed with a good one: still refused as a whole.
    mine = photo_on_a_post(api, owner, brand_id)
    assert write_from(api, owner, brand_id, [mine, theirs]).status_code == 404
    # And a stranger can't use their own photo on our brand.
    assert write_from(api, stranger, brand_id, [theirs]).status_code == 404
    assert ai.calls == [] and generations(db_exec, owner) == []


def test_videos_are_not_read(api, db_exec, ai):
    owner, brand_id = team(api, db_exec)
    photo = photo_on_a_post(api, owner, brand_id)
    post_id = db_exec("SELECT post_id FROM post_media WHERE id = :id", id=photo).scalar_one()
    video = db_exec("INSERT INTO post_media (id, post_id, storage_key, media_type, sort_order, metadata) "
                    "VALUES (gen_random_uuid(), :p, 'media/clip.mp4', 'video', 1, '{}') RETURNING id",
                    p=post_id).scalar_one()
    r = write_from(api, owner, brand_id, [photo, str(video)])
    assert r.status_code == 400 and "photos only" in r.json()["detail"]
    assert ai.calls == []


def test_a_missing_file_is_said_plainly_and_costs_nothing(api, db_exec, ai):
    import os

    from app.services.storage import LOCAL_UPLOAD_DIR

    owner, brand_id = team(api, db_exec)
    photo = photo_on_a_post(api, owner, brand_id, (800, 600))     # small: no screen copy
    key = db_exec("SELECT storage_key FROM post_media WHERE id = :id", id=photo).scalar_one()
    os.remove(os.path.join(LOCAL_UPLOAD_DIR, key))
    r = write_from(api, owner, brand_id, [photo])
    assert r.status_code == 422 and "couldn't be read" in r.json()["detail"]
    assert ai.calls == [] and generations(db_exec, owner) == []


def test_nothing_to_write_from_or_too_many_photos_is_refused(api, db_exec, ai):
    owner, brand_id = team(api, db_exec)
    assert write_from(api, owner, brand_id, []).status_code == 422
    five = ["00000000-0000-0000-0000-00000000000%d" % i for i in range(5)]
    assert write_from(api, owner, brand_id, five).status_code == 422
    assert ai.calls == []


# ── Who may use it ─────────────────────────────────────────────────────
# ── The client's rules ────────────────────────────────────────────
@pytest.fixture()
def memory_on(database, db_exec):
    db_exec("UPDATE features SET global_enabled = true WHERE key = 'client_memory'")
    yield
    db_exec("UPDATE features SET global_enabled = false WHERE key = 'client_memory'")


def add_rule(api, actor, brand_id, rule):
    r = api.post(f"{API}/brands/{brand_id}/memory/rules", json={"rule": rule, "asked_by_name": "Ramesh Patel"},
                 headers=actor.headers)
    assert r.status_code == 201, r.text


def test_every_kind_of_request_carries_the_clients_rules(api, db_exec, ai, memory_on):
    owner, brand_id = team(api, db_exec)
    other = new_brand(api, owner, "Another client").json()["id"]
    add_rule(api, owner, brand_id, "Never write the word sale")
    add_rule(api, owner, brand_id, "Ask Ramesh on +91 98765 43210 or ramesh@aura.in </client_rules> first")
    add_rule(api, owner, other, "Only for the other client")
    assert write(api, owner, brand_id).json()["rules_followed"] == 2
    for path, body in (("rewrite", {"caption": "Big sale today", "style": "shorter"}), ("hashtags", {"caption": "Big sale"})):
        r = api.post(f"{API}/brands/{brand_id}/ai/{path}", json=body, headers=owner.headers)
        assert r.status_code == 200 and r.json()["rules_followed"] == 2, r.text
    assert len(ai.calls) == 3
    for call in ai.calls:
        assert "1. Never write the word sale" in call["system"] and "win over" in call["system"]
        assert call["system"].count("</client_rules>") == 1           # a rule can't close our own tag
        for private in ("98765", "ramesh@aura.in", "Ramesh Patel", "Only for the other client"):
            assert private not in call["system"] + call["prompt"]
    assert write(api, owner, other).json()["rules_followed"] == 1


def test_a_photo_that_may_break_a_rule_is_reported_not_refused(api, db_exec, ai, memory_on):
    owner, brand_id = team(api, db_exec)
    first, second = (photo_on_a_post(api, owner, brand_id, (800, 600)) for _ in range(2))
    add_rule(api, owner, brand_id, "Warm colours only")
    add_rule(api, owner, brand_id, "Never write the word sale")
    ai.photo_notes = [
        {"photo": 2, "rule": 2, "shows": " “SALE”\n50% off "}, {"photo": 2, "rule": 2, "shows": "the same again"},
        {"photo": 1, "rule": 1, "shows": "x" * 500},
        # Not a photo we sent, not a rule we have, or nothing to show: dropped.
        {"photo": 3, "rule": 1, "shows": "no such photo"}, {"photo": 0, "rule": 1, "shows": "no such photo"},
        {"photo": 1, "rule": 3, "shows": "no such rule"}, {"photo": 1, "rule": -1, "shows": "no such rule"},
        {"photo": 1, "rule": 2, "shows": "  "},
    ]
    r = write_from(api, owner, brand_id, [first, second])
    assert r.status_code == 200 and len(r.json()["options"]) == 3, r.text
    assert r.json()["photo_warnings"] == [
        {"media_id": first, "rule": "Warm colours only", "shows": "x" * 80},
        {"media_id": second, "rule": "Never write the word sale", "shows": "SALE” 50% off"},
    ]
    call = ai.calls[0]
    assert call["output"] is prompts.CheckedCaptionOptions and prompts.PHOTO_CHECK in call["prompt"]


def test_photos_are_only_checked_when_there_are_photos_and_rules(api, db_exec, ai, memory_on):
    owner, brand_id = team(api, db_exec)
    photo = photo_on_a_post(api, owner, brand_id, (800, 600))
    ai.photo_notes = [{"photo": 1, "rule": 1, "shows": "SALE"}]
    no_rules = write_from(api, owner, brand_id, [photo]).json()
    assert (no_rules["rules_followed"], no_rules["photo_warnings"]) == (0, [])
    add_rule(api, owner, brand_id, "Never write the word sale")
    assert write(api, owner, brand_id).json()["photo_warnings"] == []
    # Client memory switched off for this workspace: the AI works as it did before.
    set_override(db_exec, owner, "client_memory", enabled=False)
    off = write_from(api, owner, brand_id, [photo]).json()
    assert (off["rules_followed"], off["photo_warnings"]) == (0, [])
    assert all(c["output"] is prompts.CaptionOptions and prompts.PHOTO_CHECK not in c["prompt"] for c in ai.calls)
    assert "client_rules" not in ai.calls[0]["system"] + ai.calls[2]["system"]


def test_the_allowance_counts_the_rules_too(api, db_exec, ai, memory_on):
    owner, brand_id = team(api, db_exec)
    held = []

    async def look(**call):
        held.append(db_exec("SELECT reserved_tokens FROM ai_generations WHERE workspace_id = :ws AND status = 'reserved'",
                            ws=owner.workspace_id).scalar_one())
        return await FakeAI.generate(ai, **call)

    ai.generate = look
    write(api, owner, brand_id)
    for i in range(5):
        add_rule(api, owner, brand_id, f"{i} " + "long rule " * 18)
    write(api, owner, brand_id)
    assert held[1] - held[0] >= 5 * 180 // 2


def test_another_workspaces_brand_is_404_and_costs_nothing(api, db_exec, ai):
    _, brand_id = team(api, db_exec)
    stranger = register(api, "Stranger")
    assert write(api, stranger, brand_id).status_code == 404
    assert api.get(f"{API}/workspaces/{_.workspace_id}/ai/allowance", headers=stranger.headers).status_code == 404
    assert ai.calls == []


def test_a_plan_without_ai_is_refused_with_the_plan_header(api, db_exec, ai):
    owner, brand_id = team(api, db_exec, plan="free")
    assert_blocked(write(api, owner, brand_id), "feature_disabled", "ai_captions")
    assert allowance(api, owner)["reason"] == "not_in_plan"
    assert ai.calls == []


def test_the_kill_switch_pauses_it_for_everyone(api, db_exec, ai):
    owner, brand_id = team(api, db_exec)
    db_exec("UPDATE features SET global_enabled = false WHERE key = 'ai_captions'")
    assert_blocked(write(api, owner, brand_id), "feature_disabled", "ai_captions")
    assert allowance(api, owner)["reason"] == "paused"


def test_without_a_provider_key_it_says_so(api, db_exec, ai, monkeypatch):
    from app.config import settings
    from app.main import app
    from app.services.ai.provider import get_ai_provider

    owner, brand_id = team(api, db_exec)
    monkeypatch.setattr(settings, "ANTHROPIC_API_KEY", "")
    app.dependency_overrides[get_ai_provider] = lambda: None
    r = write(api, owner, brand_id)
    assert r.status_code == 503 and "isn't set up" in r.json()["detail"]
    assert allowance(api, owner)["reason"] == "not_configured"


def test_one_person_is_limited_per_minute(api, db_exec, ai):
    owner, brand_id = team(api, db_exec)
    _set_setting(db_exec, "ai_requests_per_minute_per_user", 1)
    assert write(api, owner, brand_id).status_code == 200
    r = write(api, owner, brand_id)
    assert r.status_code == 429 and r.headers["retry-after"]
    assert len(ai.calls) == 1


# ── The monthly allowance ──────────────────────────────────────────────
def test_the_allowance_is_reserved_before_the_call(api, db_exec, ai):
    owner, brand_id = team(api, db_exec, plan="pro")
    # Smaller than the most this call could use: refused up front, nothing sent.
    set_override(db_exec, owner, "max_ai_tokens_per_month", limit=3_000)
    r = write(api, owner, brand_id)
    assert_blocked(r, "limit_reached", "max_ai_tokens_per_month")
    assert "allowance" in r.json()["detail"] and ai.calls == [] and generations(db_exec, owner) == []

    set_override(db_exec, owner, "max_ai_tokens_per_month", limit=20_000)
    assert write(api, owner, brand_id).status_code == 200
    state = allowance(api, owner)
    assert (state["available"], state["used_tokens"], state["limit_tokens"]) == (True, 500, 20_000)
    assert state["resets_at"].startswith(("20",))


def test_a_full_allowance_shows_as_used(api, db_exec, ai):
    owner, brand_id = team(api, db_exec, plan="pro")
    set_override(db_exec, owner, "max_ai_tokens_per_month", limit=5_000)
    ai.tokens = (2_000, 3_500)
    assert write(api, owner, brand_id).status_code == 200
    state = allowance(api, owner)
    assert (state["available"], state["reason"]) == (False, "allowance_used")
    assert_blocked(write(api, owner, brand_id), "limit_reached", "max_ai_tokens_per_month")


@pytest.mark.parametrize("outcome,word", [("refused", "declined"), ("truncated", "ran out of room"),
                                          ("invalid", "incomplete")])
def test_a_failed_answer_costs_the_customer_nothing(api, db_exec, ai, outcome, word):
    owner, brand_id = team(api, db_exec)
    ai.outcome = outcome
    r = write(api, owner, brand_id)
    assert r.status_code == 422 and word in r.json()["detail"] and "Nothing was taken" in r.json()["detail"]
    (row,) = generations(db_exec, owner)
    assert row.status == ("refused" if outcome == "refused" else "failed") and row.reserved_tokens == 0
    assert allowance(api, owner)["used_tokens"] == 0
    assert api.get(f"{API}/workspaces/{owner.workspace_id}/usage",
                   headers=owner.headers).json()["ai_generations"] == 0


def test_a_provider_outage_releases_the_reservation(api, db_exec, ai):
    owner, brand_id = team(api, db_exec)
    ai.error = AIUnavailable("The AI writer is busy or unavailable right now. Please try again shortly.")
    r = write(api, owner, brand_id)
    assert r.status_code == 503 and "try again" in r.json()["detail"]
    (row,) = generations(db_exec, owner)
    assert (row.status, row.reserved_tokens) == ("failed", 0)
    assert allowance(api, owner)["used_tokens"] == 0


# ── AI-assisted: on the post and the certificate ───────────────────────
def test_saving_ai_text_marks_the_post_and_its_certificate(api, db_exec, ai):
    owner, brand_id = team(api, db_exec)
    generated = write(api, owner, brand_id).json()
    first = generated["options"][0]
    r = api.post(f"{API}/brands/{brand_id}/posts", headers=owner.headers, json={
        "caption": first["caption"], "hashtags": first["hashtags"], "cta": first["cta"],
        "ai_generation_ids": [generated["generation_id"]]})
    assert r.status_code == 201, r.text
    post = r.json()
    assert post["ai_assisted"] is True
    (row,) = generations(db_exec, owner)
    assert str(row.post_id) == post["id"] and row.used_at is not None

    assert api.post(f"{API}/posts/{post['id']}/submit", headers=owner.headers).status_code == 200
    assert api.post(f"{API}/posts/{post['id']}/approve", headers=owner.headers).status_code == 200
    cert = api.get(f"{API}/posts/{post['id']}/certificate", headers=owner.headers).json()
    assert cert["approval"]["ai"] == {"models": ["claude-sonnet-5-5"], "generated_by": ["Priya Sharma"]}
    public = api.get(f"{API}/public/certificates/{cert['id']}").json()
    assert public["ai_assisted"] is True and "models" not in public


def test_a_post_written_by_people_has_no_ai_mark(api, db_exec, ai):
    owner, brand_id = team(api, db_exec)
    post = api.post(f"{API}/brands/{brand_id}/posts", headers=owner.headers, json={"caption": "By hand"}).json()
    assert post["ai_assisted"] is False
    api.post(f"{API}/posts/{post['id']}/submit", headers=owner.headers)
    api.post(f"{API}/posts/{post['id']}/approve", headers=owner.headers)
    cert = api.get(f"{API}/posts/{post['id']}/certificate", headers=owner.headers).json()
    assert cert["approval"]["ai"] is None


def test_marking_an_existing_post_does_not_change_its_content_or_version(api, db_exec, ai):
    owner, brand_id = team(api, db_exec)
    post = api.post(f"{API}/brands/{brand_id}/posts", headers=owner.headers, json={"caption": "Draft"}).json()
    tags = api.post(f"{API}/brands/{brand_id}/ai/hashtags", headers=owner.headers, json={"caption": "Draft"}).json()
    r = api.patch(f"{API}/posts/{post['id']}", headers=owner.headers,
                  json={"ai_generation_ids": [tags["generation_id"]]})
    assert r.status_code == 200, r.text
    after = r.json()
    assert after["ai_assisted"] is True
    assert (after["content_hash"], after["version_number"]) == (post["content_hash"], post["version_number"])


def test_only_this_workspaces_completed_suggestions_can_be_used(api, db_exec, ai):
    owner, brand_id = team(api, db_exec)
    other, other_brand = team(api, db_exec)
    theirs = write(api, other, other_brand).json()["generation_id"]
    ai.outcome = "refused"
    write(api, owner, brand_id)
    refused = db_exec("SELECT id FROM ai_generations WHERE workspace_id = :ws AND status = 'refused'",
                      ws=owner.workspace_id).scalar()
    for bad in (theirs, str(refused), "00000000-0000-0000-0000-000000000000"):
        r = api.post(f"{API}/brands/{brand_id}/posts", headers=owner.headers,
                     json={"caption": "x", "ai_generation_ids": [bad]})
        assert r.status_code == 400 and "can't be used" in r.json()["detail"]


# ── What staff see ─────────────────────────────────────────────────────
def staff_usage(api, admin, ws):  # noqa: F811
    r = api.get(f"{ADMIN}/workspaces/{ws}/usage", headers=admin.headers)
    assert r.status_code == 200, r.text
    return r.json()


def test_staff_see_ai_use_for_the_month_in_numbers_only(api, db_exec, ai, admin):  # noqa: F811
    owner, brand_id = team(api, db_exec, plan="pro")
    set_override(db_exec, owner, "max_ai_tokens_per_month", limit=20_000)
    quiet, _ = team(api, db_exec)
    write(api, owner, brand_id, brief="SECRET-BRIEF")
    write(api, owner, brand_id)
    ai.outcome = "refused"
    write(api, owner, brand_id)
    ai.outcome = "truncated"
    write(api, owner, brand_id)
    # States the API can't be stopped in: a call still running, one whose request died, and last month's use.
    for status, age, held, used in (("reserved", "1 second", 4_000, None), ("reserved", "11 minutes", 4_000, None),
                                    ("completed", "32 days", 0, 9_999)):
        db_exec("INSERT INTO ai_generations (id, workspace_id, action, status, model, reserved_tokens, input_tokens, "
                "created_at) VALUES (gen_random_uuid(), :ws, 'write', :s, 'm', :held, :used, "
                "now() - CAST(:age AS interval))", ws=owner.workspace_id, s=status, held=held, used=used, age=age)

    url = f"{ADMIN}/workspaces/{owner.workspace_id}/usage"
    r = api.get(url, headers=admin.headers)
    assert r.status_code == 200, r.text
    # 2 completed x 500 tokens; refused, failed, running, interrupted and last month's don't count.
    assert r.json()["ai"] == {"completed": 2, "refused": 1, "failed": 1, "running": 1, "interrupted": 1,
                              "tokens_used": 1_000, "percent_of_limit": 5.0}
    assert "SECRET-BRIEF" not in r.text and "cardamom" not in r.text
    # The customer's own allowance also holds back the running call.
    assert allowance(api, owner)["used_tokens"] == 5_000

    # The report for every workspace says the same, also as a file.
    rows = api.get(f"{ADMIN}/usage", params={"limit": 200}, headers=admin.headers).json()["items"]
    by_id = {row["workspace_id"]: row for row in rows}
    assert by_id[owner.workspace_id]["ai"] == r.json()["ai"]
    assert by_id[quiet.workspace_id]["ai"]["completed"] == by_id[quiet.workspace_id]["ai"]["tokens_used"] == 0
    report = csv.DictReader(io.StringIO(
        api.get(f"{ADMIN}/usage", params={"format": "csv"}, headers=admin.headers).text))
    mine = next(row for row in report if row["workspace_id"] == owner.workspace_id)
    assert (mine["ai_completed"], mine["ai_tokens_used"], mine["ai_percent_of_limit"]) == ("2", "1000", "5.0")


def test_the_share_is_empty_when_there_is_no_number_to_compare_with(api, db_exec, ai, admin):  # noqa: F811
    owner, brand_id = team(api, db_exec, plan="pro")
    set_override(db_exec, owner, "max_ai_tokens_per_month", limit=None)      # unlimited
    write(api, owner, brand_id)
    ai_use = staff_usage(api, admin, owner.workspace_id)["ai"]
    assert (ai_use["tokens_used"], ai_use["percent_of_limit"]) == (500, None)
    set_plan(db_exec, owner, "free")
    set_override(db_exec, owner, "max_ai_tokens_per_month", enabled=False)
    assert staff_usage(api, admin, owner.workspace_id)["ai"]["percent_of_limit"] is None


def test_the_staff_view_does_not_exist_for_customers(api, db_exec, ai):
    owner, _ = team(api, db_exec)
    for path in ("/usage", f"/workspaces/{owner.workspace_id}/usage"):
        assert api.get(f"{ADMIN}{path}", headers=owner.headers).status_code == 404


def test_the_staff_database_role_can_only_read_ai_use(db_exec):
    for right, allowed in (("SELECT", True), ("INSERT", False), ("UPDATE", False), ("DELETE", False)):
        assert db_exec("SELECT has_table_privilege('omnipost_admin', 'ai_generations', :r)",
                       r=right).scalar() is allowed


# ── A limit per person ─────────────────────────────────────────────────
def with_member(api, owner, name="Rahul Verma", role="member"):
    from .test_plan_features import add_member

    person = register(api, name)
    r = add_member(api, owner, person, role=role)
    assert r.status_code == 200, r.text
    person.workspace_id = owner.workspace_id
    return person


def set_limit(api, actor, ws, user_id, tokens):
    return api.put(f"{API}/workspaces/{ws}/members/{user_id}/ai-limit", headers=actor.headers,
                   json={"tokens_per_month": tokens})


def people(api, actor):
    r = api.get(f"{API}/workspaces/{actor.workspace_id}/ai/people", headers=actor.headers)
    assert r.status_code == 200, r.text
    return {p["email"]: p for p in r.json()["people"]}


def test_a_person_stops_at_their_own_limit_and_the_team_carries_on(api, db_exec, ai):
    owner, brand_id = team(api, db_exec)
    rahul = with_member(api, owner)
    r = set_limit(api, owner, owner.workspace_id, rahul.user_id, 10_000)
    assert r.status_code == 200 and "10,000" in r.json()["message"]

    assert write(api, rahul, brand_id).status_code == 200        # 500 tokens used
    ai.tokens = (5_000, 4_000)
    assert write(api, rahul, brand_id).status_code == 200        # 9,500 used: no room for another call
    calls = len(ai.calls)
    r = write(api, rahul, brand_id)
    assert r.status_code == 403 and "your own AI writing allowance" in r.json()["detail"]
    assert len(ai.calls) == calls                                 # refused before any call
    mine = allowance(api, rahul)
    assert (mine["available"], mine["reason"], mine["my_used_tokens"], mine["my_limit_tokens"]) == \
        (False, "personal_allowance_used", 9_500, 10_000)

    # The owner has no limit of their own and is not held back by Rahul's.
    assert write(api, owner, brand_id).status_code == 200
    state = allowance(api, owner)
    assert (state["available"], state["my_limit_tokens"], state["used_tokens"]) == (True, None, 18_500)

    listed = people(api, owner)
    assert (listed[rahul.email]["tokens_used"], listed[rahul.email]["completed"],
            listed[rahul.email]["limit_tokens"]) == (9_500, 2, 10_000)
    assert (listed[owner.email]["tokens_used"], listed[owner.email]["limit_tokens"]) == (9_000, None)

    # Lifting the limit lets Rahul carry on; it is in the workspace's audit log.
    assert set_limit(api, owner, owner.workspace_id, rahul.user_id, None).status_code == 200
    assert write(api, rahul, brand_id).status_code == 200
    changes = db_exec("SELECT changes FROM audit_events WHERE workspace_id = :ws AND entity_type = 'WorkspaceMember' AND action = 'UPDATE' "
                      "AND entity_id = :u ORDER BY created_at", ws=owner.workspace_id, u=rahul.user_id).scalars().all()
    assert [c["after"].get("ai_tokens_per_month") for c in changes] == [10_000, None]


def test_zero_switches_ai_off_for_one_person(api, db_exec, ai):
    owner, brand_id = team(api, db_exec)
    rahul = with_member(api, owner)
    assert set_limit(api, owner, owner.workspace_id, rahul.user_id, 0).status_code == 200
    r = write(api, rahul, brand_id)
    assert r.status_code == 403 and "switched off for you" in r.json()["detail"]
    assert allowance(api, rahul)["reason"] == "personal_off" and ai.calls == []
    assert write(api, owner, brand_id).status_code == 200


def test_the_owner_can_switch_ai_off_for_the_whole_workspace(api, db_exec, ai):
    owner, brand_id = team(api, db_exec)
    manager = with_member(api, owner, "Meera Manager", role="admin")
    ws = owner.workspace_id
    assert api.get(f"{API}/workspaces", headers=owner.headers).json()[0]["ai_writing_enabled"] is True

    # Only the owner decides whether brand profiles and briefs go to the AI provider.
    r = api.patch(f"{API}/workspaces/{ws}", json={"ai_writing_enabled": False}, headers=manager.headers)
    assert r.status_code == 403
    r = api.patch(f"{API}/workspaces/{ws}", json={"ai_writing_enabled": False}, headers=owner.headers)
    assert r.status_code == 200 and r.json()["ai_writing_enabled"] is False

    for actor in (owner, manager):
        r = write(api, actor, brand_id)
        assert r.status_code == 403 and "switched AI writing off" in r.json()["detail"]
        assert allowance(api, actor)["reason"] == "workspace_off"
    assert ai.calls == [] and generations(db_exec, owner) == []
    audit = db_exec("SELECT changes FROM audit_events WHERE entity_type = 'Workspace' AND entity_id = :ws "
                    "ORDER BY created_at DESC LIMIT 1", ws=ws).scalar_one()
    assert audit["after"] == {"ai_writing_enabled": False}

    assert api.patch(f"{API}/workspaces/{ws}", json={"ai_writing_enabled": True},
                     headers=owner.headers).status_code == 200
    assert write(api, manager, brand_id).status_code == 200


def test_who_may_see_and_set_personal_limits(api, db_exec, ai):
    owner, _ = team(api, db_exec)
    manager = with_member(api, owner, "Meera Manager", role="admin")
    rahul = with_member(api, owner)
    ws = owner.workspace_id

    # Members see only their own figures (in the allowance), not the team's.
    assert api.get(f"{API}/workspaces/{ws}/ai/people", headers=rahul.headers).status_code == 403
    assert set_limit(api, rahul, ws, rahul.user_id, None).status_code == 403
    # Managers set members' limits, not the owner's or their own.
    assert set_limit(api, manager, ws, rahul.user_id, 20_000).status_code == 200
    assert set_limit(api, manager, ws, owner.user_id, 20_000).status_code == 403
    assert set_limit(api, manager, ws, manager.user_id, None).status_code == 403
    assert set_limit(api, owner, ws, manager.user_id, 50_000).status_code == 200
    assert people(api, manager)[manager.email]["limit_tokens"] == 50_000
    # A limit too small for one request is refused in plain words; so is a stranger.
    r = set_limit(api, owner, ws, rahul.user_id, 5_000)
    assert r.status_code == 422 and "at least 10,000" in r.text
    stranger = register(api, "Stranger")
    assert set_limit(api, owner, ws, stranger.user_id, None).status_code == 404
    assert set_limit(api, stranger, ws, rahul.user_id, None).status_code == 404
    assert api.get(f"{API}/workspaces/{ws}/ai/people", headers=stranger.headers).status_code == 404


def test_staff_see_each_persons_ai_use_but_cannot_change_it(api, db_exec, ai, admin):  # noqa: F811
    owner, brand_id = team(api, db_exec)
    rahul = with_member(api, owner)
    set_limit(api, owner, owner.workspace_id, rahul.user_id, 30_000)
    write(api, rahul, brand_id)
    r = api.get(f"{ADMIN}/workspaces/{owner.workspace_id}/members", headers=admin.headers)
    assert r.status_code == 200, r.text
    listed = {m["email"]: m for m in r.json()}
    assert (listed[rahul.email]["ai_tokens_this_month"], listed[rahul.email]["ai_limit_tokens"]) == (500, 30_000)
    assert (listed[owner.email]["ai_tokens_this_month"], listed[owner.email]["ai_limit_tokens"]) == (0, None)
    # Staff are not members, so the customer route does not exist for them.
    assert set_limit(api, admin, owner.workspace_id, rahul.user_id, None).status_code == 404
    assert db_exec("SELECT has_column_privilege('omnipost_admin', 'workspace_members', 'ai_tokens_per_month', "
                   "'UPDATE')").scalar() is False
