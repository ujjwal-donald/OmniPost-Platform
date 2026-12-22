"""A slow photo upload must not lock its post (or the workspace) while the
file goes to storage, and a change that finds its post busy gets a clear
409 instead of a 500 after the statement timeout."""
import io
import os

import pytest
from PIL import Image
from sqlalchemy import create_engine, text

from app.config import settings
from app.services.storage import LOCAL_UPLOAD_DIR, LocalStorage

from .conftest import _sync_url, register

pytestmark = pytest.mark.integration


def jpeg() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (400, 300), (30, 90, 200)).save(buf, format="JPEG")
    return buf.getvalue()


def new_post(api, actor) -> str:
    brand = api.post(f"/api/v1/workspaces/{actor.workspace_id}/brands", json={"name": "Brand"},
                     headers=actor.headers).json()
    return api.post(f"/api/v1/brands/{brand['id']}/posts", json={"caption": "Hi"}, headers=actor.headers).json()["id"]


def test_deleting_a_busy_post_says_busy_instead_of_failing(api, monkeypatch):
    monkeypatch.setattr(settings, "POST_LOCK_WAIT_MS", 300)
    owner = register(api)
    post_id = new_post(api, owner)

    engine = create_engine(_sync_url())
    try:
        with engine.connect() as other:  # another request holding the post
            other.execute(text("BEGIN"))
            other.execute(text("SELECT id FROM posts WHERE id = :id FOR UPDATE"), {"id": post_id})
            r = api.delete(f"/api/v1/posts/{post_id}", headers=owner.headers)
            assert r.status_code == 409, r.text
            assert "busy" in r.json()["detail"]
            other.execute(text("ROLLBACK"))
    finally:
        engine.dispose()

    assert api.delete(f"/api/v1/posts/{post_id}", headers=owner.headers).status_code == 200


def test_upload_lets_go_of_the_post_while_the_file_uploads(api, monkeypatch):
    owner = register(api)
    post_id = new_post(api, owner)
    seen = []
    real_save = LocalStorage.save

    def slow_save(self, key, data):
        # While the file "uploads", someone else can lock the post and the workspace.
        engine = create_engine(_sync_url())
        try:
            with engine.begin() as conn:
                conn.execute(text("SELECT id FROM posts WHERE id = :id FOR UPDATE NOWAIT"), {"id": post_id})
                conn.execute(text("SELECT id FROM workspaces WHERE id = :id FOR UPDATE NOWAIT"),
                             {"id": owner.workspace_id})
            seen.append(key)
        finally:
            engine.dispose()
        real_save(self, key, data)

    monkeypatch.setattr(LocalStorage, "save", slow_save)
    r = api.post("/api/v1/media/upload", data={"post_id": post_id}, files={"file": ("p.jpg", jpeg())},
                 headers=owner.headers)
    assert r.status_code == 201, r.text
    assert seen
    assert len(api.get(f"/api/v1/posts/{post_id}", headers=owner.headers).json()["media"]) == 1


def test_post_deleted_during_upload_leaves_no_files(api, monkeypatch, db_exec):
    owner = register(api)
    post_id = new_post(api, owner)
    saved = []
    real_save = LocalStorage.save

    def save_then_post_goes(self, key, data):
        real_save(self, key, data)
        saved.append(os.path.join(LOCAL_UPLOAD_DIR, key))
        db_exec("DELETE FROM posts WHERE id = :id", id=post_id)

    monkeypatch.setattr(LocalStorage, "save", save_then_post_goes)
    r = api.post("/api/v1/media/upload", data={"post_id": post_id}, files={"file": ("p.jpg", jpeg())},
                 headers=owner.headers)
    assert r.status_code == 404, r.text
    assert saved and not any(os.path.exists(p) for p in saved)
