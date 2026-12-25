"""Attacks that worked on 25 December 2026, each kept as a test."""
import io
import json
import uuid
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from app.config import settings

from .conftest import register, run_job
from .test_audit_p0 import _png
from .test_client_approvals import API, contact, decide, draft, notes, submit, team, token_of, view
from .test_publishing import make_account, post_status, publish_now

pytestmark = pytest.mark.integration


def approved(api, t, **extra) -> str:
    post = draft(api, t.writer, t.brand_id)
    assert submit(api, t.writer, post).status_code == 200
    assert api.post(f"{API}/posts/{post}/approve", headers=t.priya.headers).status_code == 200
    return post


# ── Crashing the app ───────────────────────────────────────────────────
@pytest.mark.parametrize("path", ["/auth/login", "/public/contact", "/auth/register"])
def test_a_stranger_cannot_send_a_huge_request(api, path):
    r = api.post(API + path, content=b"[" + b"{}," * 700_000 + b"{}]", headers={"Content-Type": "application/json"})
    assert r.status_code == 413


def test_nor_in_pieces_without_saying_how_much(api):
    def pieces():
        for _ in range(40):
            yield b"x" * 65_536
    assert api.post(f"{API}/auth/login", content=pieces(), headers={"Content-Type": "application/json"}).status_code == 413


def test_a_picture_with_too_many_pixels_is_refused_before_it_is_unpacked(api):
    from PIL import Image

    t = team(api)
    post = draft(api, t.writer, t.brand_id)
    out = io.BytesIO()
    Image.new("1", (9000, 9000)).save(out, "PNG")      # 81 million pixels in a few KB
    assert len(out.getvalue()) < 100_000
    r = api.post(f"{API}/media/upload", data={"post_id": post}, files={"file": ("a.png", out.getvalue(), "image/png")}, headers=t.writer.headers)
    assert r.status_code == 400 and "megapixels" in r.json()["detail"]


def test_a_photo_named_gif_still_loses_its_location(api):
    from PIL import Image

    from app.api.v1.media import _strip_exif

    exif = Image.Exif()
    exif[0x010F] = "SecretPhone"
    out = io.BytesIO()
    Image.new("RGB", (20, 20)).save(out, "JPEG", exif=exif, comment=b"SecretPlace")
    assert b"SecretPhone" in out.getvalue()
    clean = _strip_exif(out.getvalue(), "image/jpeg")
    assert b"Secret" not in clean


def test_a_damaged_photo_is_refused_not_kept(api):
    t = team(api)
    post = draft(api, t.writer, t.brand_id)
    r = api.post(f"{API}/media/upload", data={"post_id": post}, headers=t.writer.headers,
                 files={"file": ("a.png", _png()[:40] + b"broken" * 20, "image/png")})
    assert r.status_code == 400


@pytest.mark.parametrize("text", ["nul \x00 here", "\ud800"])
def test_text_the_database_cannot_hold_is_an_error_message_not_a_crash(api, text):
    t = team(api)
    body = json.dumps({"caption": text, "title": "x"})
    headers = {**t.writer.headers, "Content-Type": "application/json"}
    assert api.post(f"{API}/brands/{t.brand_id}/posts", content=body, headers=headers).status_code == 422
    body = json.dumps({"email": "a@b.co", "password": text})
    assert api.post(f"{API}/auth/login", content=body, headers=headers).status_code in (401, 422)


@pytest.mark.parametrize("query", ["posts?page=9223372036854775807", "calendar?end_date=0001-01-01", "calendar?start_date=9999-12-31",
                                   "notifications?page=99999999999999999999"])
def test_absurd_pages_and_dates(api, query):
    t = team(api)
    assert api.get(f"{API}/workspaces/{t.ws}/{query}", headers=t.writer.headers).status_code in (400, 422)


def test_a_rejected_password_is_not_repeated_back(api):
    r = api.post(f"{API}/auth/register", json={"email": "x", "password": "my-own-password-1", "full_name": "A", "accept_terms": True})
    assert r.status_code == 422 and "my-own-password-1" not in r.text


def test_nested_guidelines_cannot_break_the_brand_list(api):
    owner = register(api)
    deep = []
    for _ in range(120):
        deep = [deep]
    url = f"{API}/workspaces/{owner.workspace_id}/brands"
    assert api.post(url, json={"name": "n", "brand_guidelines": {"a": deep}}, headers=owner.headers).status_code == 422
    assert api.post(url, json={"name": "n", "brand_guidelines": {"colors": [{"hex": "#fff"}]}}, headers=owner.headers).status_code == 201
    assert api.get(url, headers=owner.headers).status_code == 200


def test_long_names_do_not_break_signing_up_or_approving(api):
    r = api.post(f"{API}/auth/register", json={"email": f"{uuid.uuid4().hex[:8]}@example.com", "password": "password123",
                                               "full_name": "N" * 255, "accept_terms": True})
    assert r.status_code == 201
    t = team(api)
    api.patch(f"{API}/auth/me", json={"full_name": "P" * 250}, headers=t.priya.headers)
    post = draft(api, t.writer, t.brand_id)
    assert submit(api, t.writer, post, assign_to_user_id=t.priya.user_id).status_code == 200
    assert api.post(f"{API}/posts/{post}/approve", headers=t.priya.headers).status_code == 200
    second = draft(api, t.writer, t.brand_id)
    link = submit(api, t.writer, second, assign_to_contact_id=contact(api, t)).json()["approval_link"]["url"]
    r = api.post(f"{API}/public/approval/decide", json={"token": token_of(link), "decision": "approve", "name": "C" * 120})
    assert r.status_code == 200, r.text


# ── Leaking ────────────────────────────────────────────────────────────
def test_an_answered_link_never_shows_the_next_draft(api):
    t = team(api)
    post = draft(api, t.writer, t.brand_id, caption="First version")
    token = token_of(submit(api, t.writer, post, assign_to_contact_id=contact(api, t)).json()["approval_link"]["url"])
    assert "First version" in view(api, token).text
    assert decide(api, token, "request_changes", note="Please change it").status_code == 200
    assert api.patch(f"{API}/posts/{post}", json={"caption": "Internal: not for the client"}, headers=t.writer.headers).status_code == 200
    r = view(api, token)
    assert r.status_code == 200 and "Internal" not in r.text and r.json()["platforms"] == []


def test_a_link_ends_with_the_person_who_sent_it(api):
    t = team(api)
    post = draft(api, t.owner, t.brand_id)
    submit(api, t.owner, post)
    made = api.post(f"{API}/posts/{post}/approval-links", json={"contact_id": contact(api, t)}, headers=t.priya.headers)
    assert made.status_code in (200, 201), made.text
    body = made.json()
    token = token_of(body.get("url") or body["approval_link"]["url"])
    assert view(api, token).status_code == 200
    r = api.delete(f"{API}/workspaces/{t.ws}/members/{t.priya.user_id}", headers=t.owner.headers)
    assert "1 client link they sent stopped working" in r.json()["message"]
    assert view(api, token).status_code == 404 and decide(api, token).status_code == 404


def test_disconnecting_throws_the_keys_away(api, db_exec):
    from app.services.encryption import decrypt_token

    t = team(api)
    account = make_account(api, t.owner)["id"]
    assert api.delete(f"{API}/social/accounts/{account}", headers=t.owner.headers).status_code == 200
    token, refresh = db_exec("SELECT access_token_encrypted, refresh_token_encrypted FROM social_accounts WHERE id = :a", a=account).one()
    assert decrypt_token(token) == "" and refresh is None


def test_a_formula_in_a_workspace_name_is_plain_text_in_the_export(api, db_exec):
    owner, staff = register(api), register(api)
    db_exec("UPDATE users SET platform_role = 'super_admin' WHERE id = :u", u=staff.user_id)
    api.patch(f"{API}/workspaces/{owner.workspace_id}", json={"name": '=HYPERLINK("http://evil")'}, headers=owner.headers)
    text = api.get(f"{API}/admin/usage", params={"format": "csv"}, headers=staff.headers).text
    assert "'=HYPERLINK" in text and ',"=HYPERLINK' not in text and ",=HYPERLINK" not in text


def test_private_answers_are_never_cached(api):
    owner = register(api)
    assert api.get(f"{API}/workspaces", headers=owner.headers).headers["cache-control"] == "no-store"


# ── Taking over ────────────────────────────────────────────────────────
@pytest.mark.parametrize("platform", ["facebook", "linkedin"])
def test_only_the_browser_that_started_can_finish_connecting(api, monkeypatch, platform):
    """Otherwise a stranger who approves a link sent to them hands over their pages."""
    for key in ("META_APP_ID", "META_APP_SECRET", "LINKEDIN_CLIENT_ID", "LINKEDIN_CLIENT_SECRET"):
        monkeypatch.setattr(settings, key, "set")
    attacker = register(api)
    api.cookies.clear()
    r = api.post(f"{API}/social/workspaces/{attacker.workspace_id}/connect/{platform}", headers=attacker.headers)
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie
    state = httpx.URL(r.json()["authorization_url"]).params["state"]
    api.cookies.clear()                                      # the victim's browser
    r = api.get(f"{API}/social/callback/{platform}", params={"state": state, "code": "x"}, follow_redirects=False)
    assert r.status_code == 403


def test_someone_removed_while_connecting_gets_nothing(api, monkeypatch):
    for key in ("META_APP_ID", "META_APP_SECRET"):
        monkeypatch.setattr(settings, key, "set")
    t = team(api)
    r = api.post(f"{API}/social/workspaces/{t.ws}/connect/facebook", headers=t.priya.headers)
    state = httpx.URL(r.json()["authorization_url"]).params["state"]
    api.delete(f"{API}/workspaces/{t.ws}/members/{t.priya.user_id}", headers=t.owner.headers)
    r = api.get(f"{API}/social/callback/facebook", params={"state": state, "code": "x"}, follow_redirects=False)
    assert "reason=denied" in r.headers["location"]


def test_a_manager_cannot_rewrite_and_approve_alone(api):
    t = team(api)
    post = draft(api, t.writer, t.brand_id)
    assert api.patch(f"{API}/posts/{post}", json={"caption": "My own text"}, headers=t.priya.headers).status_code == 200
    assert submit(api, t.priya, post).status_code == 200
    assert api.post(f"{API}/posts/{post}/approve", headers=t.priya.headers).status_code == 403
    assert api.post(f"{API}/posts/{post}/approve", headers=t.amit.headers).status_code == 200


def test_a_stranger_cannot_use_up_a_teams_requests(api, monkeypatch):
    t = team(api)
    monkeypatch.setattr(settings, "RATE_LIMIT_WORKSPACE_PER_MINUTE", 3)
    api.cookies.clear()
    codes = [api.get(f"{API}/workspaces/{t.ws}/posts").status_code for _ in range(6)]
    assert 429 in codes
    assert api.get(f"{API}/workspaces/{t.ws}/posts", headers=t.writer.headers).status_code == 200


def test_free_workspaces_are_not_endless(api):
    owner = register(api)
    codes = [api.post(f"{API}/workspaces", json={"name": f"w{i}"}, headers=owner.headers).status_code for i in range(11)]
    assert codes[:9] == [201] * 9 and codes[-1] == 403


# ── Posting twice, or to the wrong client ──────────────────────────────
def test_a_dropped_answer_is_never_sent_again(monkeypatch):
    from app.core.exceptions import UnknownOutcomePublishError
    from app.services.publishing import facebook

    real = httpx.Client
    monkeypatch.setattr(facebook.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(
        lambda r: (_ for _ in ()).throw(httpx.RemoteProtocolError("Server disconnected without sending a response."))), **kw))
    with pytest.raises(UnknownOutcomePublishError):
        facebook.FacebookAdapter().publish("text", [], "EAAreal", {"page_id": "1"})


def test_a_half_sent_post_cannot_be_cancelled_and_sent_again(api, db_exec):
    t = team(api)
    post = approved(api, t)
    fb, li = make_account(api, t.owner)["id"], make_account(api, t.owner, "linkedin")["id"]
    jobs = publish_now(api, t.owner, post, [fb, li])
    assert run_job(jobs[fb])["status"] == "published"
    db_exec("UPDATE posts SET status = 'scheduled' WHERE id = :p", p=post)     # as it was before the fix
    assert api.delete(f"{API}/posts/{post}/schedule", headers=t.owner.headers).status_code == 409
    db_exec("UPDATE posts SET status = 'approved' WHERE id = :p", p=post)
    r = api.post(f"{API}/posts/{post}/publish-now", json={"social_account_ids": [fb]}, headers=t.owner.headers)
    assert r.status_code == 409 and "already went to" in r.json()["detail"]


def test_a_retry_keeps_the_post_locked_while_another_account_has_it(api, db_exec):
    from app.db.session import worker_session
    from app.models import JobStatus, PublishJob
    from app.workers.tasks.publish import _others_under_way

    t = team(api)
    post = approved(api, t)
    fb, li = make_account(api, t.owner)["id"], make_account(api, t.owner, "linkedin")["id"]
    jobs = publish_now(api, t.owner, post, [fb, li])
    with worker_session() as db:
        assert _others_under_way(db, db.get(PublishJob, uuid.UUID(jobs[li]))) is False
    assert run_job(jobs[fb])["status"] == "published"
    with worker_session() as db:
        job = db.get(PublishJob, uuid.UUID(jobs[li]))
        assert job.status == JobStatus.QUEUED and _others_under_way(db, job) is True
    assert post_status(api, t.owner, post) == "publishing"
    assert api.patch(f"{API}/posts/{post}", json={"caption": "x"}, headers=t.writer.headers).status_code == 409


def test_a_removed_brand_posts_nothing_more(api, db_exec):
    t = team(api)
    post, late = approved(api, t), approved(api, t)
    account = make_account(api, t.owner)["id"]
    when = (datetime.now(timezone.utc) + timedelta(days=3)).isoformat()
    r = api.post(f"{API}/posts/{post}/schedule", headers=t.owner.headers,
                 json={"social_account_ids": [account], "scheduled_at": when, "timezone": "UTC"})
    assert r.status_code == 200, r.text
    job = r.json()["jobs"][0]["id"]
    sending = publish_now(api, t.owner, late, [account])[account]
    db_exec("UPDATE posts SET status = 'publishing' WHERE id = :p", p=late)     # already on its way to the worker
    assert api.delete(f"{API}/brands/{t.brand_id}", headers=t.owner.headers).status_code == 200
    assert db_exec("SELECT status FROM publish_jobs WHERE id = :j", j=job).scalar() == "cancelled"
    assert post_status(api, t.owner, post) == "approved"
    assert run_job(sending) == {"status": "failed", "reason": "brand_inactive"}
    assert api.post(f"{API}/brands/{t.brand_id}/posts", json={"caption": "x"}, headers=t.writer.headers).status_code == 409


def test_our_own_technical_errors_are_not_shown_to_customers(api, monkeypatch):
    from app.services.publishing.facebook import FacebookAdapter

    def broken(*a, **k):
        raise RuntimeError("connect to db-internal-7.local failed for user omnipost_app")

    from app.workers.tasks import publish as task

    assert task._public_error(RuntimeError("db-internal-7.local")) == "Something went wrong on our side."
    monkeypatch.setattr(FacebookAdapter, "publish", broken)
    t = team(api)
    post = approved(api, t)
    account = make_account(api, t.owner)["id"]
    job = publish_now(api, t.owner, post, [account])[account]
    try:
        run_job(job)
    except Exception:  # noqa: BLE001 — Celery's own retry signal
        pass
    assert "db-internal" not in api.get(f"{API}/posts/{post}/jobs", headers=t.owner.headers).text


# ── Emails and reminders ───────────────────────────────────────────────
def test_two_email_runs_never_overlap(database):
    from app.workers.tasks import email as task

    with task.one_run() as first, task.one_run() as second:
        assert first is True and second is False
    with task.one_run() as again:
        assert again is True


def test_reminders_reach_posts_behind_a_full_page(api, db_exec, monkeypatch):
    from app.workers.tasks import approvals as task

    from .test_approval_deadlines import _run_reminders, _set_round

    monkeypatch.setattr(task, "REMINDER_PAGE", 1)
    t = team(api)
    posts = []
    for hours in (3, 4, 5):
        post = draft(api, t.writer, t.brand_id)
        assert submit(api, t.writer, post, assign_to_user_id=t.priya.user_id).status_code == 200
        _set_round(db_exec, post, due_in_hours=hours)
        posts.append(post)
    _run_reminders()
    told = {n["post_id"] for n in notes(api, t.priya, t.ws) if n["type"] == "approval_due_soon"}
    assert told == set(posts)


def test_error_reports_carry_no_passwords(monkeypatch):
    import sentry_sdk

    from app.core import observability

    seen = {}
    monkeypatch.setattr(settings, "SENTRY_DSN", "https://a@example.invalid/1")
    monkeypatch.setattr(sentry_sdk, "init", lambda **kw: seen.update(kw))
    observability.init_error_reporting("test")
    assert seen["include_local_variables"] is False and seen["event_scrubber"].recursive is True
    assert "query_string" not in seen["before_send"]({"request": {"query_string": "code=1"}}, {})["request"]
