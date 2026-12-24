"""Performance numbers: collecting them at the right ages, and showing them
to the right people (workers/tasks/metrics.py, services/metrics.py)."""
import base64
import hashlib
import hmac
import json
from datetime import datetime, timedelta, timezone

import pytest

from app.config import settings
from app.services import insights
from app.workers.tasks import metrics as task

from .conftest import register, run_job
from .test_client_approvals import API, draft, submit, team
from .test_plan_features import assert_blocked, set_override
from .test_publishing import make_account, publish_now

pytestmark = pytest.mark.integration
FEATURE = "post_analytics"


@pytest.fixture(autouse=True)
def switched_on(database, db_exec):
    """Released, as staff would; and no work left over from other tests."""
    db_exec("UPDATE features SET global_enabled = true WHERE key = :k", k=FEATURE)
    db_exec("UPDATE publish_jobs SET processed_at = now() - interval '400 days' WHERE status = 'completed'")
    yield
    db_exec("UPDATE features SET global_enabled = false WHERE key = :k", k=FEATURE)


def ago(hours: float) -> datetime:
    return datetime.now(timezone.utc) - timedelta(hours=hours)


def posted(api, db_exec, t, hours: float, platforms=("facebook",), post_format=None) -> tuple[str, dict]:
    """A post that went out `hours` ago; returns it and its job per platform."""
    post_id = draft(api, t.writer, t.brand_id)
    assert submit(api, t.writer, post_id).status_code == 200
    assert api.post(f"{API}/posts/{post_id}/approve", headers=t.priya.headers).status_code == 200
    accounts = {make_account(api, t.owner, p)["id"]: p for p in platforms if p != "instagram"}
    jobs = {accounts[a]: j for a, j in publish_now(api, t.owner, post_id, list(accounts)).items()}
    for job_id in jobs.values():
        assert run_job(job_id)["status"] == "published"
    db_exec("UPDATE publish_jobs SET processed_at = :w WHERE post_id = :p", w=ago(hours), p=post_id)
    if post_format:      # an Instagram Story needs a photo; its kind is all that matters here
        db_exec("UPDATE publish_jobs SET result = result || jsonb_build_object('format', cast(:f as text)) WHERE post_id = :p", f=post_format, p=post_id)
    return post_id, jobs


def move(db_exec, post_id, hours: float) -> None:
    db_exec("UPDATE publish_jobs SET processed_at = :w WHERE post_id = :p", w=ago(hours), p=post_id)


def stages(db_exec, post_id) -> list[tuple]:
    return [tuple(r) for r in db_exec(
        "SELECT s.stage, s.error FROM post_metric_snapshots s JOIN publish_jobs j ON j.id = s.publish_job_id "
        "WHERE j.post_id = :p ORDER BY s.fetched_at", p=post_id).all()]


def collect() -> dict:
    return task.collect_post_metrics.apply().get()


def of_post(api, actor, post_id):
    return api.get(f"{API}/posts/{post_id}/metrics", headers=actor.headers)


def analytics(api, actor, ws, **params):
    return api.get(f"{API}/workspaces/{ws}/analytics", params=params, headers=actor.headers)


# ── Collecting ─────────────────────────────────────────────────────────
def test_a_post_is_read_once_at_each_age(api, db_exec):
    t = team(api)
    post, _ = posted(api, db_exec, t, 0.5)
    collect()
    assert stages(db_exec, post) == []                         # too early
    assert of_post(api, t.writer, post).json()[0]["state"] == "pending"
    move(db_exec, post, 1.2)
    collect(), collect()                                       # the second run finds nothing to do
    assert stages(db_exec, post) == [("1h", None)]
    first = of_post(api, t.writer, post).json()[0]
    assert first["state"] == "ok" and first["numbers"]["views"] > 0 and first["numbers"]["saves"] is None
    for hours, stage in ((25, "24h"), (73, "3d"), (169, "7d"), (337, "14d"), (721, "30d")):
        move(db_exec, post, hours)
        collect()
        assert stages(db_exec, post)[-1] == (stage, None)
    move(db_exec, post, 800)
    collect()
    assert len(stages(db_exec, post)) == 6                     # and then never again
    assert of_post(api, t.writer, post).json()[0]["numbers"]["views"] > first["numbers"]["views"]


def test_a_worker_that_was_off_reads_the_current_age_only(api, db_exec):
    t = team(api)
    post, _ = posted(api, db_exec, t, 200)
    collect()
    assert stages(db_exec, post) == [("7d", None)]


def test_a_story_is_read_before_its_numbers_vanish(api, db_exec):
    t = team(api)
    post, _ = posted(api, db_exec, t, 6.5, post_format="story")
    collect()
    move(db_exec, post, 23.5)
    collect()
    assert stages(db_exec, post) == [("6h", None), ("23h", None)]
    late, _ = posted(api, db_exec, t, 25, post_format="story")
    collect()
    assert stages(db_exec, late) == []


@pytest.mark.parametrize("why", ["feature off", "workspace suspended", "disconnected", "needs reconnecting", "linkedin", "no id"])
def test_posts_that_are_not_read(api, db_exec, why):
    t = team(api)
    post, _ = posted(api, db_exec, t, 30, ("linkedin" if why == "linkedin" else "facebook",))
    if why == "feature off":
        set_override(db_exec, t.owner, FEATURE, enabled=False)
    elif why == "workspace suspended":
        db_exec("UPDATE workspaces SET status='suspended', suspended_at=now(), suspended_reason='x' WHERE id = :w", w=t.ws)
    elif why == "disconnected":
        db_exec("UPDATE social_accounts SET is_active = false WHERE workspace_id = :w", w=t.ws)
    elif why == "needs reconnecting":
        db_exec("UPDATE social_accounts SET needs_reauth = true WHERE workspace_id = :w", w=t.ws)
    elif why == "no id":
        db_exec("""UPDATE publish_jobs SET result = '{"platform_post_id": null}' WHERE post_id = :p""", p=post)
    collect()
    assert stages(db_exec, post) == []


def test_a_missing_permission_asks_to_reconnect_and_publishing_goes_on(api, db_exec, monkeypatch):
    t = team(api)
    post, _ = posted(api, db_exec, t, 2)
    asked = []

    def refuse(platform, **kw):
        asked.append(kw["post_id"])
        raise insights.InsightsError("permission")

    monkeypatch.setattr(task.insights, "fetch", refuse)
    collect(), collect()
    assert len(asked) == 1                                     # not asked again
    assert of_post(api, t.writer, post).json()[0]["state"] == "reconnect"
    assert len(analytics(api, t.writer, t.ws).json()["reconnect"]) == 1
    account = api.get(f"{API}/social/workspaces/{t.ws}/accounts", headers=t.owner.headers).json()[0]
    assert account["needs_reauth"] is False                    # posting is not affected


@pytest.mark.parametrize("kind,saved,state", [("gone", True, "unavailable"), ("too_few", True, "too_few"), ("refused", True, "unavailable"), ("transient", False, "pending")])
def test_refusals_are_kept_and_no_answer_is_tried_again(api, db_exec, monkeypatch, kind, saved, state):
    t = team(api)
    post, _ = posted(api, db_exec, t, 2)

    def fail(platform, **kw):
        raise insights.InsightsError(kind)

    monkeypatch.setattr(task.insights, "fetch", fail)
    collect()
    assert stages(db_exec, post) == ([("1h", kind)] if saved else [])
    assert of_post(api, t.writer, post).json()[0]["state"] == state
    if not saved:                                              # three hours later we stop trying for this age
        move(db_exec, post, 5)
        collect()
        assert stages(db_exec, post) == [("1h", kind)]
    monkeypatch.undo()
    move(db_exec, post, 25)                                    # the next age starts afresh
    collect()
    assert of_post(api, t.writer, post).json()[0]["state"] == "ok"


def test_a_busy_account_is_left_alone_for_the_rest_of_the_run(api, db_exec, monkeypatch):
    t = team(api)
    posted(api, db_exec, t, 2)
    db_exec("UPDATE publish_jobs SET social_account_id = (SELECT id FROM social_accounts WHERE workspace_id = :w LIMIT 1) "
            "WHERE post_id IN (SELECT p.id FROM posts p JOIN brands b ON b.id = p.brand_id WHERE b.workspace_id = :w)", w=t.ws)
    second, _ = posted(api, db_exec, t, 2)
    db_exec("UPDATE publish_jobs SET social_account_id = (SELECT id FROM social_accounts WHERE workspace_id = :w ORDER BY connected_at LIMIT 1) "
            "WHERE post_id IN (SELECT p.id FROM posts p JOIN brands b ON b.id = p.brand_id WHERE b.workspace_id = :w)", w=t.ws)
    calls = []

    def busy(platform, **kw):
        calls.append(1)
        raise insights.InsightsError("limited")

    monkeypatch.setattr(task.insights, "fetch", busy)
    collect()
    assert len(calls) == 1


def test_nothing_is_called_in_production_before_meta_approves(api, db_exec, monkeypatch):
    t = team(api)
    post, _ = posted(api, db_exec, t, 2)
    monkeypatch.setattr(type(settings), "is_production", property(lambda self: True))
    monkeypatch.setattr(task.insights, "fetch", lambda *a, **k: pytest.fail("called"))
    collect()
    assert stages(db_exec, post) == []


# ── Showing ────────────────────────────────────────────────────────────
def test_analytics_adds_up_and_leaves_gaps_visible(api, db_exec):
    t = team(api)
    both, jobs = posted(api, db_exec, t, 30, ("facebook", "linkedin"))
    big, big_jobs = posted(api, db_exec, t, 50)
    old, _ = posted(api, db_exec, t, 24 * 10)
    collect()
    db_exec("UPDATE post_metric_snapshots SET views=100, likes=5, comments=1, shares=0, saves=NULL WHERE publish_job_id = :j", j=jobs["facebook"])
    db_exec("UPDATE post_metric_snapshots SET views=900, likes=50, comments=NULL, shares=10, saves=NULL WHERE publish_job_id = :j", j=big_jobs["facebook"])
    body = analytics(api, t.writer, t.ws, days=7, tz="Asia/Kolkata").json()
    assert body["posts"] == 2                                  # the ten-day-old one is outside
    assert body["totals"] == {"placements": 3, "measured": 2, "views": 1000, "likes": 55, "comments": 1, "shares": 10, "saves": None}
    by = {c["platform"]: c for c in body["channels"]}
    assert by["linkedin"]["measured"] == 0 and by["linkedin"]["views"] is None        # not 0
    assert [p["post_id"] for p in body["top_posts"]] == [big, both]
    assert (body["top_posts"][0]["views"], body["top_posts"][0]["interactions"]) == (900, 60)
    assert sum(w["posts"] for w in body["weekdays"]) == 2
    assert analytics(api, t.writer, t.ws, days=30).json()["posts"] == 3
    states = {p["platform"]: p["state"] for p in of_post(api, t.writer, both).json()}
    assert states == {"facebook": "ok", "linkedin": "not_offered"}


def test_one_brand_only(api, db_exec):
    t = team(api)
    posted(api, db_exec, t, 30)
    other = api.post(f"{API}/workspaces/{t.ws}/brands", json={"name": "Other"}, headers=t.owner.headers).json()["id"]
    assert analytics(api, t.writer, t.ws, brand_id=t.brand_id).json()["posts"] == 1
    empty = analytics(api, t.writer, t.ws, brand_id=other).json()
    assert empty["posts"] == 0 and empty["totals"]["views"] is None and empty["top_posts"] == []


def test_outsiders_and_strange_requests(api, db_exec):
    t, other = team(api), team(api)
    post, _ = posted(api, db_exec, t, 30)
    collect()
    assert of_post(api, other.owner, post).status_code == 404
    assert analytics(api, other.owner, t.ws).status_code == 404
    assert analytics(api, other.owner, other.ws, brand_id=t.brand_id).status_code == 404
    # In both teams, but this brand is not in this workspace.
    db_exec("INSERT INTO workspace_members (id, workspace_id, user_id, role) VALUES (gen_random_uuid(), :w, :u, 'member')", w=t.ws, u=other.owner.user_id)
    assert analytics(api, other.owner, other.ws, brand_id=t.brand_id).status_code == 404
    assert analytics(api, t.owner, t.ws, days=31).status_code == 422
    assert analytics(api, t.owner, t.ws, tz="Mars/Base").status_code == 200
    api.cookies.clear()
    assert api.get(f"{API}/workspaces/{t.ws}/analytics").status_code == 401


def test_it_belongs_to_the_plan(api, db_exec):
    t = team(api)
    post, _ = posted(api, db_exec, t, 30)
    set_override(db_exec, t.owner, FEATURE, enabled=False)
    assert_blocked(of_post(api, t.owner, post), "feature_disabled", FEATURE)
    assert_blocked(analytics(api, t.owner, t.ws), "feature_disabled", FEATURE)


def test_it_is_off_for_everyone_until_released(api, db_exec):
    db_exec("UPDATE features SET global_enabled = false WHERE key = :k", k=FEATURE)
    owner = register(api)
    assert_blocked(analytics(api, owner, owner.workspace_id), "feature_disabled", FEATURE)


def test_the_monthly_report_has_them_only_when_the_plan_does(api, db_exec):
    t = team(api)
    post, jobs = posted(api, db_exec, t, 2, ("facebook", "linkedin"))
    collect()
    month = f"{ago(2):%Y-%m}"
    get = lambda: api.get(f"{API}/brands/{t.brand_id}/report", params={"month": month}, headers=t.writer.headers).json()  # noqa: E731
    body = get()
    assert body["performance"]["measured"] == 1 and body["performance"]["placements"] == 2
    channels = {c["platform"]: c["numbers"] for c in body["posts"][0]["channels"]}
    assert channels["facebook"]["views"] == body["performance"]["views"] and channels["linkedin"] is None
    set_override(db_exec, t.owner, FEATURE, enabled=False)
    body = get()
    assert body["performance"] is None and all(c["numbers"] is None for c in body["posts"][0]["channels"])


def test_meta_data_deletion_deletes_the_numbers(api, db_exec, monkeypatch):
    monkeypatch.setattr(settings, "META_APP_SECRET", "s3cret")
    t, other = team(api), team(api)
    post, _ = posted(api, db_exec, t, 30)
    kept, _ = posted(api, db_exec, other, 30)
    collect()
    db_exec("UPDATE social_accounts SET platform_metadata = platform_metadata || '{\"fb_user_id\": \"fbu-1\"}', is_active = false WHERE workspace_id = :w", w=t.ws)
    payload = base64.urlsafe_b64encode(json.dumps({"user_id": "fbu-1"}).encode()).decode().rstrip("=")
    sig = base64.urlsafe_b64encode(hmac.new(b"s3cret", payload.encode(), hashlib.sha256).digest()).decode().rstrip("=")
    assert api.post(f"{API}/webhooks/meta/data-deletion", data={"signed_request": f"{sig}.{payload}"}).status_code == 200
    assert stages(db_exec, post) == [] and len(stages(db_exec, kept)) == 1
