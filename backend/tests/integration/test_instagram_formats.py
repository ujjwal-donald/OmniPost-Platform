"""Instagram formats through the API: the check, approval rules, publishing."""

import pytest

from app.core.exceptions import RetryablePublishError
from app.services.publishing.instagram import InstagramAdapter

from ..test_instagram_media import movie
from .conftest import register, run_job
from .test_linkedin_photos import photo, validate
from .test_publishing import jobs_by_account, make_account, post_status, publish_now

pytestmark = pytest.mark.integration
API = "/api/v1"


def draft(api, actor, files, post_format=None) -> str:
    brand = api.post(f"{API}/workspaces/{actor.workspace_id}/brands", json={"name": "Brand"}, headers=actor.headers).json()
    targets = {"instagram": {"format": post_format}} if post_format else {}
    post = api.post(f"{API}/brands/{brand['id']}/posts", json={"caption": "Our week", "platform_targets": targets},
                    headers=actor.headers).json()
    for name, data in files:
        r = api.post(f"{API}/media/upload", data={"post_id": post["id"]}, files={"file": (name, data)}, headers=actor.headers)
        assert r.status_code == 201, r.text
    return post["id"]


def approve(api, actor, post_id):
    for step in ("submit", "approve"):
        r = api.post(f"{API}/posts/{post_id}/{step}", headers=actor.headers)
        assert r.status_code == 200, r.text


def get(api, actor, post_id):
    return api.get(f"{API}/posts/{post_id}", headers=actor.headers).json()


def reorder(api, actor, post_id, ids):
    return api.patch(f"{API}/media/reorder", json={"post_id": post_id, "media_ids": ids}, headers=actor.headers)


@pytest.fixture(scope="module")
def owner(api):
    return register(api)


@pytest.fixture(scope="module")
def account(api, owner):
    return make_account(api, owner, platform="instagram")


@pytest.mark.parametrize("files, post_format", [
    ([("a.jpg", photo("JPEG")), ("b.png", photo("PNG"))], None),
    ([("v.mp4", movie())], "reel"),
    ([("a.jpg", photo("JPEG"))], "story"),
])
def test_each_format_passes_the_check_and_publishes(api, owner, account, files, post_format):
    post_id = draft(api, owner, files, post_format)
    approve(api, owner, post_id)
    check = validate(api, owner, post_id, account["id"])
    assert check["ok"] is True, check
    if post_format == "story":
        assert check["rendered_text"] == "" and any("no caption" in w for w in check["warnings"])

    job_id = publish_now(api, owner, post_id, [account["id"]])[account["id"]]
    assert run_job(job_id)["status"] == "published"
    assert jobs_by_account(api, owner, post_id)[account["id"]]["result"]["format"] == (post_format or "feed")


def test_upload_keeps_size_and_length_and_the_check_uses_them(api, owner, account):
    post_id = draft(api, owner, [("v.mp4", movie(seconds=75, turned=True))], "story")
    (item,) = get(api, owner, post_id)["media"]
    assert (item["width"], item["height"], item["duration_seconds"]) == (1080, 1920, 75.0)
    assert any("60 seconds" in e for e in validate(api, owner, post_id, account["id"])["errors"])


def test_reels_only_on_instagram(api, owner):
    post_id = draft(api, owner, [])
    r = api.patch(f"{API}/posts/{post_id}", json={"platform_targets": {"facebook": {"format": "reel"}}}, headers=owner.headers)
    assert r.status_code == 422 and "only be posted to Instagram" in r.text


def test_changing_format_or_order_needs_approval_again(api, owner):
    post_id = draft(api, owner, [("a.jpg", photo("JPEG")), ("b.jpg", photo("JPEG"))])
    ids = [m["id"] for m in get(api, owner, post_id)["media"]]
    approve(api, owner, post_id)

    assert reorder(api, owner, post_id, ids).status_code == 200   # same order: nothing changed
    assert post_status(api, owner, post_id) == "approved"

    assert reorder(api, owner, post_id, ids[::-1]).status_code == 200
    assert post_status(api, owner, post_id) == "draft"
    assert [m["id"] for m in get(api, owner, post_id)["media"]] == ids[::-1]

    approve(api, owner, post_id)
    api.patch(f"{API}/posts/{post_id}", json={"platform_targets": {"instagram": {"format": "story"}}}, headers=owner.headers)
    assert post_status(api, owner, post_id) == "draft"


def test_order_is_locked_while_waiting_and_checked_at_publish(api, owner, account, db_exec):
    post_id = draft(api, owner, [("a.jpg", photo("JPEG")), ("b.jpg", photo("JPEG"))])
    # Give the two photos IDs in the opposite order to their positions, so that
    # the older way of hashing (IDs sorted) gives a different value.
    ids = sorted((m["id"] for m in get(api, owner, post_id)["media"]), reverse=True)
    assert reorder(api, owner, post_id, ids).status_code == 200
    api.post(f"{API}/posts/{post_id}/submit", headers=owner.headers)
    assert reorder(api, owner, post_id, ids[::-1]).status_code == 409
    assert api.post(f"{API}/posts/{post_id}/approve", headers=owner.headers).status_code == 200
    job_id = publish_now(api, owner, post_id, [account["id"]])[account["id"]]

    for position, media_id in enumerate(ids[::-1]):
        db_exec("UPDATE post_media SET sort_order = :o WHERE id = :m", o=position, m=media_id)
    # The new order now equals sorted IDs, which was never approved in either way of hashing.
    assert run_job(job_id)["reason"] == "hash_mismatch"


def test_post_approved_before_the_order_rule_still_publishes(api, owner, account, db_exec):
    from app.core.security import compute_content_hash

    post_id = draft(api, owner, [("a.jpg", photo("JPEG")), ("b.jpg", photo("JPEG"))])
    ids = sorted((m["id"] for m in get(api, owner, post_id)["media"]), reverse=True)
    reorder(api, owner, post_id, ids)
    approve(api, owner, post_id)
    old = compute_content_hash("Our week", sorted(ids), [], None, {})
    db_exec("UPDATE posts SET content_hash = :h WHERE id = :p", h=old, p=post_id)
    db_exec("UPDATE approval_logs SET content_hash_at_action = :h WHERE post_id = :p", h=old, p=post_id)

    api.patch(f"{API}/posts/{post_id}", json={"title": "Only the team sees this"}, headers=owner.headers)
    assert post_status(api, owner, post_id) == "approved"
    job_id = publish_now(api, owner, post_id, [account["id"]])[account["id"]]
    assert run_job(job_id)["status"] == "published"


def test_changing_photos_of_a_failed_post_makes_it_a_draft(api, owner, db_exec):
    post_id = draft(api, owner, [("a.jpg", photo("JPEG"))])
    approve(api, owner, post_id)
    db_exec("UPDATE posts SET status = 'failed' WHERE id = :p", p=post_id)
    (item,) = get(api, owner, post_id)["media"]
    assert api.delete(f"{API}/media/{item['id']}", headers=owner.headers).status_code == 200
    assert post_status(api, owner, post_id) == "draft"


def test_containers_are_kept_on_the_job_for_the_next_attempt(api, owner, account, db_exec, monkeypatch):
    seen = []

    def slow_then_fine(self, caption, media_urls, access_token, account_metadata, progress=None, **kw):
        seen.append(dict(progress.data))
        if len(seen) == 1:
            progress.save({"creation_id": "C1"})
            raise RetryablePublishError("still processing")
        return {"platform_post_id": "1", "url": None, "published_at": None}

    monkeypatch.setattr(InstagramAdapter, "publish", slow_then_fine)
    post_id = draft(api, owner, [("v.mp4", movie())], "reel")
    approve(api, owner, post_id)
    job_id = publish_now(api, owner, post_id, [account["id"]])[account["id"]]
    run_job(job_id)
    if len(seen) == 1:   # eager mode didn't run the retry itself
        assert db_exec("SELECT publish_progress FROM publish_jobs WHERE id = :j", j=job_id).scalar() == {"creation_id": "C1"}
        run_job(job_id)
    assert seen[1] == {"creation_id": "C1"}
    assert post_status(api, owner, post_id) == "published"


def test_client_and_certificate_see_the_format(api, owner, db_exec):
    post_id = draft(api, owner, [("a.jpg", photo("JPEG"))], "story")
    approve(api, owner, post_id)
    snapshot = db_exec("SELECT snapshot FROM approval_certificates WHERE post_id = :p", p=post_id).scalar()
    (ig,) = [p for p in snapshot["platforms"] if p["platform"] == "instagram"]
    assert ig == {"platform": "instagram", "format": "story", "text": ""}


def test_client_link_shows_the_format_and_a_story_without_words(api):
    from .test_client_approvals import contact, submit, team, token_of, view

    t = team(api)
    contact_id = contact(api, t)
    post = api.post(f"{API}/brands/{t.brand_id}/posts", headers=t.owner.headers, json={
        "caption": "Only for the team", "platform_targets": {"instagram": {"format": "story"}, "facebook": {"cta": "Visit"}}}).json()
    r = submit(api, t.owner, post["id"], assign_to_contact_id=contact_id)
    assert r.status_code == 200, r.text
    platforms = {p["platform"]: p for p in view(api, token_of(r.json()["approval_link"]["url"])).json()["platforms"]}
    assert platforms["instagram"]["format"] == "story" and platforms["instagram"]["text"] == ""
    assert platforms["facebook"]["format"] == "feed" and "Only for the team" in platforms["facebook"]["text"]


@pytest.mark.parametrize("files", [[("a.jpg", photo("JPEG")), ("b.webp", photo("WEBP"))], [("v.mp4", movie())]])
def test_facebook_posts_several_photos_or_a_video(api, owner, files):
    page = make_account(api, owner, platform="facebook")
    post_id = draft(api, owner, files)
    approve(api, owner, post_id)
    assert validate(api, owner, post_id, page["id"])["ok"] is True
    job_id = publish_now(api, owner, post_id, [page["id"]])[page["id"]]
    assert run_job(job_id)["status"] == "published"


def test_facebook_refuses_photos_with_a_video(api, owner):
    page = make_account(api, owner, platform="facebook")
    post_id = draft(api, owner, [("a.jpg", photo("JPEG")), ("v.mp4", movie())])
    check = validate(api, owner, post_id, page["id"])
    assert check["ok"] is False and "not both" in check["errors"][0]
