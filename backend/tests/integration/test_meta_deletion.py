"""Meta's two callbacks (api/v1/webhooks.py): "remove the app" stops us using the
accounts; "delete my data" erases everything that came from Meta."""
import base64
import hashlib
import hmac
import json

import pytest

from app.config import settings

from .conftest import run_job
from .test_client_approvals import API, draft, submit, team
from .test_publishing import make_account, publish_now

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
def secret(monkeypatch):
    monkeypatch.setattr(settings, "META_APP_SECRET", "s3cret")


def call(api, what, fb_user, key=b"s3cret"):
    payload = base64.urlsafe_b64encode(json.dumps({"user_id": fb_user}).encode()).decode().rstrip("=")
    sig = base64.urlsafe_b64encode(hmac.new(key, payload.encode(), hashlib.sha256).digest()).decode().rstrip("=")
    return api.post(f"{API}/webhooks/meta/{what}", data={"signed_request": f"{sig}.{payload}"})


def connected(api, db_exec, t, fb_user, platforms=("facebook",)) -> tuple[str, dict]:
    """A published post, on accounts connected through this Facebook login."""
    post = draft(api, t.writer, t.brand_id)
    submit(api, t.writer, post)
    assert api.post(f"{API}/posts/{post}/approve", headers=t.priya.headers).status_code == 200
    accounts = {p: make_account(api, t.owner, p, name=f"Secret {p} name") for p in platforms}
    for job in publish_now(api, t.owner, post, [a["id"] for a in accounts.values()]).values():
        assert run_job(job)["status"] == "published"
    db_exec("UPDATE social_accounts SET platform_metadata = platform_metadata || jsonb_build_object('fb_user_id', cast(:f as text)) "
            "WHERE workspace_id = :w AND platform IN ('facebook', 'instagram')", f=fb_user, w=t.ws)
    return post, accounts


def everything(db_exec, ws) -> str:
    """All we hold that could name the account or its posts on the platform."""
    parts = [t for q in (
        "SELECT row_to_json(a)::text FROM social_accounts a WHERE workspace_id = :w",
        "SELECT row_to_json(j)::text FROM publish_jobs j JOIN social_accounts a ON a.id = j.social_account_id WHERE a.workspace_id = :w",
        "SELECT row_to_json(p)::text FROM posts p JOIN brands b ON b.id = p.brand_id WHERE b.workspace_id = :w",
        "SELECT row_to_json(n)::text FROM notifications n WHERE workspace_id = :w",
        "SELECT row_to_json(e)::text FROM audit_events e WHERE workspace_id = :w")
        for t in db_exec(q, w=ws).scalars()]
    return " ".join(parts)


def test_data_deletion_erases_everything_from_meta(api, db_exec):
    from app.services.encryption import decrypt_token

    t = team(api)
    post, accounts = connected(api, db_exec, t, "fbu-erase")
    account = accounts["facebook"]
    mock_id = db_exec("SELECT result->>'platform_post_id' FROM publish_jobs WHERE post_id = :p", p=post).scalar()
    before = everything(db_exec, t.ws)
    traces = [account["platform_account_id"] if "platform_account_id" in account else "mock-facebook-", "Secret facebook name", "fbu-erase", mock_id]
    assert all(x in before for x in traces)

    r = call(api, "data-deletion", "fbu-erase")
    assert r.status_code == 200 and r.json()["confirmation_code"] in r.json()["url"]
    after = everything(db_exec, t.ws)
    assert [x for x in traces if x in after] == []
    token = db_exec("SELECT access_token_encrypted FROM social_accounts WHERE id = :a", a=account["id"]).scalar()
    assert decrypt_token(token) == ""

    # What the team made is still theirs, and the screens still work.
    body = api.get(f"{API}/posts/{post}", headers=t.writer.headers).json()
    assert body["status"] == "published" and body["caption"].startswith("Diwali offer")
    assert api.get(f"{API}/posts/{post}/jobs", headers=t.writer.headers).status_code == 200
    assert api.get(f"{API}/posts/{post}/certificate", headers=t.writer.headers).status_code == 200
    assert api.get(f"{API}/social/workspaces/{t.ws}/accounts", headers=t.owner.headers).json() == []
    # Asked again: nothing left to do, same kind of answer.
    assert call(api, "data-deletion", "fbu-erase").status_code == 200


def test_it_also_covers_accounts_disconnected_before(api, db_exec):
    t = team(api)
    _, accounts = connected(api, db_exec, t, "fbu-old")
    assert api.delete(f"{API}/social/accounts/{accounts['facebook']['id']}", headers=t.owner.headers).status_code == 200
    assert call(api, "data-deletion", "fbu-old").status_code == 200
    assert "Secret facebook name" not in everything(db_exec, t.ws)


def test_nobody_elses_accounts_are_touched(api, db_exec):
    t, other = team(api), team(api)
    connected(api, db_exec, t, "fbu-a", ("facebook", "linkedin"))
    connected(api, db_exec, other, "fbu-b")
    assert call(api, "data-deletion", "fbu-a").status_code == 200
    names = {a["account_name"] for a in api.get(f"{API}/social/workspaces/{t.ws}/accounts", headers=t.owner.headers).json()}
    assert names == {"Secret linkedin name"}                     # not from Meta
    assert len(api.get(f"{API}/social/workspaces/{other.ws}/accounts", headers=other.owner.headers).json()) == 1
    assert "Secret facebook name" in everything(db_exec, other.ws)


def test_removing_the_app_only_stops_us_using_the_accounts(api, db_exec):
    t = team(api)
    connected(api, db_exec, t, "fbu-remove")
    assert call(api, "deauthorize", "fbu-remove").status_code == 200
    assert api.get(f"{API}/social/workspaces/{t.ws}/accounts", headers=t.owner.headers).json() == []
    assert "Secret facebook name" in everything(db_exec, t.ws)


@pytest.mark.parametrize("fb_user", ["", "nobody"])
def test_an_unknown_or_empty_person_changes_nothing(api, db_exec, fb_user):
    t = team(api)
    connected(api, db_exec, t, "fbu-stays")
    for what in ("data-deletion", "deauthorize"):
        assert call(api, what, fb_user).status_code == 200
    assert len(api.get(f"{API}/social/workspaces/{t.ws}/accounts", headers=t.owner.headers).json()) == 1


def test_only_meta_can_ask(api, db_exec):
    t = team(api)
    connected(api, db_exec, t, "fbu-safe")
    assert call(api, "data-deletion", "fbu-safe", key=b"wrong").status_code == 403
    assert "Secret facebook name" in everything(db_exec, t.ws)
