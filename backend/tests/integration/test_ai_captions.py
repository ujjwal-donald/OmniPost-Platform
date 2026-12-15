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

    async def generate(self, *, model, system, prompt, output, max_tokens, effort):
        self.calls.append(dict(model=model, system=system, prompt=prompt, output=output,
                               max_tokens=max_tokens, effort=effort))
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
    assert body["model"] == "claude-opus-5-5" and len(body["options"]) == 3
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


# ── Who may use it ─────────────────────────────────────────────────────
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
    assert cert["approval"]["ai"] == {"models": ["claude-opus-5-5"], "generated_by": ["Priya Sharma"]}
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
