"""Brand logos: the link is made when the logo is shown, so it never goes
stale; a typed-in link or a removed logo lets go of the uploaded file."""
import os

import pytest

from app.services.storage import LOCAL_UPLOAD_DIR

from .conftest import register
from .test_audit_p0 import _png

pytestmark = pytest.mark.integration


def brand_with_logo(api, owner) -> tuple[dict, str]:
    brand = api.post(f"/api/v1/workspaces/{owner.workspace_id}/brands", json={"name": "Logo Brand"},
                     headers=owner.headers).json()
    r = api.post(f"/api/v1/brands/{brand['id']}/logo", files={"file": ("logo.png", _png())}, headers=owner.headers)
    assert r.status_code == 200, r.text
    key = api.get(f"/api/v1/brands/{brand['id']}", headers=owner.headers).json()["brand_guidelines"]["_logo_storage_key"]
    assert r.json()["logo_url"] == f"/static/uploads/{key}"
    return brand, key


def test_logo_link_is_made_from_the_stored_file_not_saved(api, db_exec):
    owner = register(api)
    brand, key = brand_with_logo(api, owner)

    saved = db_exec("SELECT logo_url FROM brands WHERE id = :id", id=brand["id"]).scalar_one()
    assert saved is None  # no signed link stored to go stale
    shown = f"/static/uploads/{key}"
    assert api.get(f"/api/v1/brands/{brand['id']}", headers=owner.headers).json()["logo_url"] == shown
    listed = api.get(f"/api/v1/workspaces/{owner.workspace_id}/brands", headers=owner.headers).json()
    assert [b["logo_url"] for b in listed if b["id"] == brand["id"]] == [shown]


def test_a_logo_saved_the_old_way_still_shows(api, db_exec):
    owner = register(api)
    brand, key = brand_with_logo(api, owner)
    db_exec("UPDATE brands SET logo_url = 'https://expired.example/old-signed-link' WHERE id = :id", id=brand["id"])
    assert api.get(f"/api/v1/brands/{brand['id']}", headers=owner.headers).json()["logo_url"] == f"/static/uploads/{key}"


@pytest.mark.parametrize("new_link", ["https://cdn.example.com/logo.png", None])
def test_typing_a_link_or_removing_the_logo_lets_go_of_the_upload(api, new_link):
    owner = register(api)
    brand, key = brand_with_logo(api, owner)
    assert os.path.exists(os.path.join(LOCAL_UPLOAD_DIR, key))

    r = api.patch(f"/api/v1/brands/{brand['id']}", json={"logo_url": new_link}, headers=owner.headers)
    assert r.status_code == 200, r.text
    assert r.json()["logo_url"] == new_link
    assert "_logo_storage_key" not in r.json()["brand_guidelines"]
    assert not os.path.exists(os.path.join(LOCAL_UPLOAD_DIR, key))


def test_editing_other_fields_keeps_the_uploaded_logo(api):
    owner = register(api)
    brand, key = brand_with_logo(api, owner)
    r = api.patch(f"/api/v1/brands/{brand['id']}", json={"name": "Renamed", "brand_guidelines": {"palette": ["#000"]}},
                  headers=owner.headers)
    assert r.json()["logo_url"] == f"/static/uploads/{key}"
    assert os.path.exists(os.path.join(LOCAL_UPLOAD_DIR, key))
