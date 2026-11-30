"""LinkedIn photo posts through the API: the dry run and a (mock) publish."""
import io

import pytest
from PIL import Image

from .conftest import register, run_job
from .test_publishing import jobs_by_account, make_account, post_status, publish_now

pytestmark = pytest.mark.integration


def photo(fmt: str) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (16, 16), (200, 120, 40)).save(buf, format=fmt)
    return buf.getvalue()


def post_with_photos(api, actor, files: list[tuple[str, bytes]]) -> str:
    brand = api.post(f"/api/v1/workspaces/{actor.workspace_id}/brands", json={"name": "Brand"},
                     headers=actor.headers).json()
    post = api.post(f"/api/v1/brands/{brand['id']}/posts", json={"caption": "Our week (in photos)"},
                    headers=actor.headers).json()
    for name, data in files:
        r = api.post("/api/v1/media/upload", data={"post_id": post["id"]}, files={"file": (name, data)},
                     headers=actor.headers)
        assert r.status_code == 201, r.text
    assert api.post(f"/api/v1/posts/{post['id']}/submit", headers=actor.headers).status_code == 200
    assert api.post(f"/api/v1/posts/{post['id']}/approve", headers=actor.headers).status_code == 200
    return post["id"]


def validate(api, actor, post_id, account_id) -> dict:
    r = api.post(f"/api/v1/posts/{post_id}/validate", json={"social_account_ids": [account_id]}, headers=actor.headers)
    assert r.status_code == 200, r.text
    return r.json()["results"][0]


def test_linkedin_photos_pass_the_dry_run_and_publish(api):
    owner = register(api)
    acct = make_account(api, owner, platform="linkedin")
    post_id = post_with_photos(api, owner, [("a.jpg", photo("JPEG")), ("b.png", photo("PNG"))])

    check = validate(api, owner, post_id, acct["id"])
    assert check["ok"] is True, check
    assert not any("text only" in w for w in check["warnings"])

    jobs = publish_now(api, owner, post_id, [acct["id"]])
    assert run_job(jobs[acct["id"]])["status"] == "published"
    assert post_status(api, owner, post_id) == "published"
    assert jobs_by_account(api, owner, post_id)[acct["id"]]["status"] == "completed"


def test_linkedin_dry_run_refuses_webp_but_facebook_does_not(api):
    owner = register(api)
    linkedin = make_account(api, owner, platform="linkedin")
    facebook = make_account(api, owner, platform="facebook")
    post_id = post_with_photos(api, owner, [("a.webp", photo("WEBP"))])

    li = validate(api, owner, post_id, linkedin["id"])
    assert li["ok"] is False
    assert any("WEBP" in e for e in li["errors"])
    assert validate(api, owner, post_id, facebook["id"])["ok"] is True
