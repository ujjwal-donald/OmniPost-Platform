"""The monthly brand report and the agency logo (plan stage B-0)."""
import os
from datetime import datetime, timedelta, timezone

import pytest

from app.services.reports import month_window, previous_month
from app.services.storage import LOCAL_UPLOAD_DIR

from .conftest import register, run_job
from .test_audit_p0 import _png
from .test_client_approvals import API, contact, decide, draft, submit, team, token_of
from .test_plan_features import assert_blocked, set_override
from .test_publishing import make_account, publish_now

pytestmark = pytest.mark.integration


def report(api, actor, brand_id, month="2026-03", tz="Asia/Kolkata"):
    return api.get(f"{API}/brands/{brand_id}/report", params={"month": month, "tz": tz}, headers=actor.headers)


def at(text: str) -> datetime:
    return datetime.fromisoformat(text)


def published(api, db_exec, t, when: datetime, platforms=("facebook",)) -> str:
    """A post approved by Priya and sent to one account per platform at `when`."""
    post_id = draft(api, t.writer, t.brand_id)
    assert submit(api, t.writer, post_id).status_code == 200
    assert api.post(f"{API}/posts/{post_id}/approve", headers=t.priya.headers).status_code == 200
    accounts = [make_account(api, t.owner, p)["id"] for p in platforms]
    for job_id in publish_now(api, t.owner, post_id, accounts).values():
        assert run_job(job_id)["status"] == "published"
    db_exec("UPDATE publish_jobs SET processed_at = :w WHERE post_id = :p", w=when, p=post_id)
    return post_id


def set_decision(db_exec, post_id, *, sent: datetime, decided: datetime, due: datetime | None) -> None:
    db_exec("UPDATE approval_logs SET created_at = :s, due_at = :d WHERE post_id = :p AND action = 'submitted'",
            s=sent, d=due, p=post_id)
    db_exec("UPDATE approval_logs SET created_at = :w WHERE post_id = :p AND action IN ('approved', 'rejected')",
            w=decided, p=post_id)


def test_month_boundaries():
    start, end = month_window("2026-12", "Asia/Kolkata")
    assert start == at("2026-11-30T18:30:00+00:00") and end == at("2026-12-31T18:30:00+00:00")
    assert previous_month("2026-01") == "2025-12" and previous_month("2026-12") == "2026-11"


def test_report_counts_the_months_posts_in_the_readers_time_zone(api, db_exec):
    t = team(api)
    # 1 March 00:30 in India is still February in UTC.
    first = published(api, db_exec, t, at("2026-02-28T19:00:00+00:00"), ("facebook", "linkedin"))
    second = published(api, db_exec, t, at("2026-03-20T10:00:00+00:00"))
    published(api, db_exec, t, at("2026-02-10T10:00:00+00:00"))      # the month before
    published(api, db_exec, t, at("2026-03-31T18:30:00+00:00"))      # 1 April 00:00 in India

    r = report(api, t.writer, t.brand_id)                            # any member may read it
    assert r.status_code == 200, r.text
    body = r.json()
    assert [p["post_id"] for p in body["posts"]] == [first, second]
    assert body["posts_published"] == 2 and body["previous_posts_published"] == 1
    assert body["channels"] == [{"platform": "facebook", "posts": 2}, {"platform": "linkedin", "posts": 1}]
    assert {c["platform"] for c in body["posts"][0]["channels"]} == {"facebook", "linkedin"}
    assert body["brand_name"] == "Sunrise Bakery" and body["month_finished"] is True

    # In UTC the first one belongs to February, the last one to March.
    assert report(api, t.writer, t.brand_id, tz="UTC").json()["posts_published"] == 2
    assert report(api, t.writer, t.brand_id, month="2026-02", tz="UTC").json()["posts_published"] == 2


def test_approval_numbers(api, db_exec):
    t = team(api)
    ids = []
    for _ in range(2):
        post_id = draft(api, t.writer, t.brand_id)
        submit(api, t.writer, post_id)
        assert api.post(f"{API}/posts/{post_id}/approve", headers=t.priya.headers).status_code == 200
        ids.append(post_id)
    # Sent in February, approved in March: counted in March, two hours, in time.
    set_decision(db_exec, ids[0], sent=at("2026-02-28T17:30:00+00:00"), decided=at("2026-02-28T19:30:00+00:00"),
                 due=at("2026-03-02T00:00:00+00:00"))
    # Four hours, one hour late.
    set_decision(db_exec, ids[1], sent=at("2026-03-05T06:00:00+00:00"), decided=at("2026-03-05T10:00:00+00:00"),
                 due=at("2026-03-05T09:00:00+00:00"))
    # A client approves a third, without a deadline, in six hours.
    third = draft(api, t.writer, t.brand_id)
    link = submit(api, t.writer, third, assign_to_contact_id=contact(api, t)).json()["approval_link"]
    assert decide(api, token_of(link["url"])).status_code == 200
    set_decision(db_exec, third, sent=at("2026-03-06T06:00:00+00:00"), decided=at("2026-03-06T12:00:00+00:00"), due=None)
    # And one is sent back.
    fourth = draft(api, t.writer, t.brand_id)
    submit(api, t.writer, fourth)
    r = api.post(f"{API}/posts/{fourth}/reject", json={"reason": "Wrong price"}, headers=t.priya.headers)
    assert r.status_code == 200, r.text
    set_decision(db_exec, fourth, sent=at("2026-03-07T06:00:00+00:00"), decided=at("2026-03-07T07:00:00+00:00"), due=None)

    assert report(api, t.owner, t.brand_id).json()["approvals"] == {
        "approved": 3, "approved_by_client": 1, "changes_requested": 1, "median_approval_minutes": 240.0,
        "with_deadline": 2, "on_time": 1, "on_time_percent": 50,
    }


def test_a_second_round_is_measured_from_its_own_submission(api, db_exec):
    t = team(api)
    post_id = draft(api, t.writer, t.brand_id)
    submit(api, t.writer, post_id)
    api.post(f"{API}/posts/{post_id}/reject", json={"reason": "Shorter please"}, headers=t.priya.headers)
    db_exec("UPDATE approval_logs SET created_at = '2026-03-01T06:00:00+00:00' WHERE post_id = :p", p=post_id)
    assert submit(api, t.writer, post_id).status_code == 200
    db_exec("UPDATE approval_logs SET created_at = '2026-03-09T06:00:00+00:00' "
            "WHERE post_id = :p AND created_at > '2026-03-02'", p=post_id)
    assert api.post(f"{API}/posts/{post_id}/approve", headers=t.priya.headers).status_code == 200
    db_exec("UPDATE approval_logs SET created_at = '2026-03-09T06:30:00+00:00' "
            "WHERE post_id = :p AND action = 'approved'", p=post_id)
    approvals = report(api, t.owner, t.brand_id).json()["approvals"]
    assert approvals["median_approval_minutes"] == 30.0
    assert approvals["approved"] == 1 and approvals["changes_requested"] == 1


def test_publishing_reliability(api, db_exec):
    t = team(api)
    published(api, db_exec, t, at("2026-03-10T10:00:00+00:00"), ("facebook", "linkedin"))
    failed = published(api, db_exec, t, at("2026-03-11T10:00:00+00:00"))
    unknown = published(api, db_exec, t, at("2026-03-12T10:00:00+00:00"))
    db_exec("UPDATE publish_jobs SET status = 'failed' WHERE post_id = :p", p=failed)
    db_exec("UPDATE publish_jobs SET status = 'needs_review' WHERE post_id = :p", p=unknown)
    body = report(api, t.owner, t.brand_id).json()
    assert body["publishing"] == {"sent": 2, "failed": 1, "needs_review": 1, "success_percent": 50}
    assert body["posts_published"] == 1


def test_an_empty_month_says_unknown_not_zero_percent(api):
    owner = register(api)
    brand = api.post(f"{API}/workspaces/{owner.workspace_id}/brands", json={"name": "Quiet"}, headers=owner.headers).json()
    body = report(api, owner, brand["id"]).json()
    assert body["posts"] == [] and body["channels"] == []
    assert body["publishing"]["success_percent"] is None
    assert body["approvals"]["on_time_percent"] is None and body["approvals"]["median_approval_minutes"] is None


def test_month_must_be_real_and_started(api):
    t = team(api)
    for bad in ("2026-13", "march", "2026-3"):
        assert report(api, t.owner, t.brand_id, month=bad).status_code == 422
    soon = datetime.now(timezone.utc) + timedelta(days=40)
    assert report(api, t.owner, t.brand_id, month=soon.strftime("%Y-%m")).status_code == 400
    now = datetime.now(timezone.utc)
    current = report(api, t.owner, t.brand_id, month=now.strftime("%Y-%m"), tz="Mars/Olympus")
    assert current.status_code == 200
    assert current.json()["month_finished"] is False and current.json()["timezone"] == "UTC"


def test_report_is_private_and_a_plan_feature(api, db_exec):
    t = team(api)
    assert report(api, register(api, "Stranger"), t.brand_id).status_code == 404
    assert api.get(f"{API}/brands/{t.brand_id}/report", params={"month": "2026-03"}).status_code == 401
    set_override(db_exec, t.owner, "branded_reports", enabled=False)
    assert_blocked(report(api, t.owner, t.brand_id), "feature_disabled", "branded_reports")


def _stored(url: str) -> str:
    return os.path.join(LOCAL_UPLOAD_DIR, url.removeprefix("/static/uploads/"))


def test_agency_logo(api, db_exec):
    t = team(api)
    path = f"{API}/workspaces/{t.ws}/logo"

    def send(actor, name="logo.png", data=None):
        return api.post(path, files={"file": (name, data or _png())}, headers=actor.headers)

    assert send(t.writer).status_code == 403                      # owners and managers only
    assert send(register(api, "Stranger")).status_code == 404
    assert send(t.owner, data=b"not a picture").status_code == 400

    first = send(t.owner)
    assert first.status_code == 200, first.text
    first_url = first.json()["logo_url"]
    assert first_url.startswith(f"/static/uploads/workspaces/{t.ws}/logo-") and os.path.exists(_stored(first_url))
    assert report(api, t.writer, t.brand_id).json()["agency_logo_url"] == first_url

    second_url = send(t.priya).json()["logo_url"]
    assert not os.path.exists(_stored(first_url)) and os.path.exists(_stored(second_url))

    assert api.delete(path, headers=t.writer.headers).status_code == 403
    assert api.delete(path, headers=t.owner.headers).json()["logo_url"] is None
    assert not os.path.exists(_stored(second_url))
    assert api.delete(path, headers=t.owner.headers).status_code == 200    # nothing left to remove
    audited = db_exec("SELECT count(*) FROM audit_events WHERE workspace_id = :w AND entity_type = 'Workspace' "
                      "AND changes->'after' ? 'logo_file'", w=t.ws).scalar_one()
    assert audited == 3
