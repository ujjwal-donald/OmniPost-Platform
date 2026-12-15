"""Big photos get a smaller copy for the app's screens; publishing and
deleting still handle the original."""
import io
import os

import pytest
from PIL import Image

from app.services.storage import LOCAL_UPLOAD_DIR

from .conftest import register

pytestmark = pytest.mark.integration


def jpeg(size) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, (30, 90, 200)).save(buf, format="JPEG")
    return buf.getvalue()


def local_file(url: str) -> str:
    return os.path.join(LOCAL_UPLOAD_DIR, url.removeprefix("/static/uploads/"))


def new_post(api, actor) -> str:
    brand = api.post(f"/api/v1/workspaces/{actor.workspace_id}/brands", json={"name": "Brand"},
                     headers=actor.headers).json()
    return api.post(f"/api/v1/brands/{brand['id']}/posts", json={"caption": "Hi"}, headers=actor.headers).json()["id"]


def upload(api, actor, post_id, data) -> dict:
    r = api.post("/api/v1/media/upload", data={"post_id": post_id}, files={"file": ("p.jpg", data)},
                 headers=actor.headers)
    assert r.status_code == 201, r.text
    return r.json()


def test_big_photo_is_shown_small_and_deleted_with_its_copy(api, db_exec):
    owner = register(api)
    post_id = new_post(api, owner)
    item = upload(api, owner, post_id, jpeg((3000, 2000)))

    shown = item["media_url"]
    assert shown.endswith("-display.jpg")
    assert Image.open(local_file(shown)).size == (1600, 1067)
    assert api.get(f"/api/v1/posts/{post_id}", headers=owner.headers).json()["media"][0]["media_url"] == shown

    original_key = db_exec("SELECT storage_key FROM post_media WHERE id = :id", id=item["id"]).scalar_one()
    original = os.path.join(LOCAL_UPLOAD_DIR, original_key)
    assert Image.open(original).size == (3000, 2000)  # publishing uses the full photo
    assert item["metadata"]["file_size"] == os.path.getsize(original)

    assert api.delete(f"/api/v1/media/{item['id']}", headers=owner.headers).status_code == 200
    assert not os.path.exists(original) and not os.path.exists(local_file(shown))


def test_small_photo_is_shown_as_it_is(api):
    owner = register(api)
    item = upload(api, owner, new_post(api, owner), jpeg((800, 600)))
    assert not item["media_url"].endswith("-display.jpg")


def test_deleting_the_post_deletes_both_files(api):
    owner = register(api)
    post_id = new_post(api, owner)
    shown = local_file(upload(api, owner, post_id, jpeg((2400, 2400)))["media_url"])
    original = shown.replace("-display.jpg", ".jpg")
    assert os.path.exists(shown) and os.path.exists(original)

    assert api.delete(f"/api/v1/posts/{post_id}", headers=owner.headers).status_code == 200
    assert not os.path.exists(shown) and not os.path.exists(original)
