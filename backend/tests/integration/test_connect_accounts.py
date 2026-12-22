"""Connecting real accounts: the sign-in round trip, against fake platforms."""
import base64
import hashlib
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from app.config import settings
from app.services import linkedin_oauth, meta_oauth, x_oauth
from app.services.encryption import decrypt_token
from app.services.publishing.x import XAdapter
from .conftest import register, run_job
from .test_publishing import approved_post, jobs_by_account, make_account, publish_now

pytestmark = pytest.mark.integration
SOCIAL = "/api/v1/social"


@pytest.fixture()
def linkedin(monkeypatch):
    """Answers like LinkedIn; change `token` or `status` to make it misbehave."""
    monkeypatch.setattr(settings, "LINKEDIN_CLIENT_ID", "client-1")
    monkeypatch.setattr(settings, "LINKEDIN_CLIENT_SECRET", "secret-1")

    class Fake:
        status = 200
        token = {"access_token": "li-token", "expires_in": 5184000, "scope": "openid,profile,w_member_social"}
        forms: list = []

        def __call__(self, request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith("/accessToken"):
                self.forms.append(dict(httpx.QueryParams(request.content.decode())))
                return httpx.Response(self.status, json=self.token)
            assert request.headers["authorization"] == "Bearer li-token"
            return httpx.Response(200, json={"sub": "abc123", "name": "Asha Rao"})

    fake, real = Fake(), httpx.AsyncClient
    fake.forms = []
    monkeypatch.setattr(linkedin_oauth.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(fake), **kw))
    return fake


def start(api, actor, provider="linkedin") -> dict:
    r = api.post(f"{SOCIAL}/workspaces/{actor.workspace_id}/connect/{provider}", headers=actor.headers)
    assert r.status_code == 200, r.text
    return {k: v[0] for k, v in parse_qs(urlparse(r.json()["authorization_url"]).query).items()}


def finish(api, provider="linkedin", **params) -> dict:
    r = api.get(f"{SOCIAL}/callback/{provider}", params=params, follow_redirects=False)
    assert r.status_code == 307, r.text
    return {k: v[0] for k, v in parse_qs(urlparse(r.headers["location"]).query).items()}


def accounts(api, actor) -> list:
    return api.get(f"{SOCIAL}/workspaces/{actor.workspace_id}/accounts", headers=actor.headers).json()


def test_linkedin_profile_is_connected_and_reconnected_in_place(api, linkedin, db_exec):
    owner = register(api)
    asked = start(api, owner)
    assert asked["scope"] == "openid profile w_member_social" and asked["client_id"] == "client-1"
    assert asked["redirect_uri"].endswith("/api/v1/social/callback/linkedin")

    assert finish(api, state=asked["state"], code="c1") == {"platform": "linkedin", "connected": "1"}
    assert linkedin.forms[0]["code"] == "c1" and linkedin.forms[0]["redirect_uri"] == asked["redirect_uri"]
    (account,) = accounts(api, owner)
    assert (account["platform"], account["account_name"], account["account_type"]) == ("linkedin", "Asha Rao", "profile")
    token, meta = db_exec("SELECT access_token_encrypted, platform_metadata FROM social_accounts WHERE id = :i",
                          i=account["id"]).one()
    assert "li-token" not in token and meta == {"author_urn": "urn:li:person:abc123"}

    db_exec("UPDATE social_accounts SET needs_reauth = true WHERE id = :i", i=account["id"])
    finish(api, state=start(api, owner)["state"], code="c2")
    (again,) = accounts(api, owner)
    assert again["id"] == account["id"] and again["needs_reauth"] is False


def test_linkedin_state_works_once_and_only_for_linkedin(api, linkedin, monkeypatch):
    monkeypatch.setattr(settings, "META_APP_ID", "m")
    monkeypatch.setattr(settings, "META_APP_SECRET", "s")
    owner = register(api)
    state = start(api, owner)["state"]
    finish(api, state=state, code="c")
    for bad in (state, "made-up", start(api, owner, "facebook")["state"]):
        assert api.get(f"{SOCIAL}/callback/linkedin", params={"state": bad, "code": "c"}).status_code == 403


@pytest.mark.parametrize("error, reason", [
    ("user_cancelled_login", "denied"), ("user_cancelled_authorize", "denied"),
    ("unauthorized_scope_error", "app_setup")])
def test_linkedin_errors_are_explained(api, linkedin, error, reason):
    owner = register(api)
    assert finish(api, state=start(api, owner)["state"], error=error)["reason"] == reason
    assert accounts(api, owner) == [] and linkedin.forms == []


def test_linkedin_failed_exchange_or_missing_permission_saves_nothing(api, linkedin):
    owner = register(api)
    linkedin.status = 400
    assert finish(api, state=start(api, owner)["state"], code="c")["reason"] == "exchange_failed"
    linkedin.status, linkedin.token = 200, {**linkedin.token, "scope": "openid,profile"}
    assert finish(api, state=start(api, owner)["state"], code="c")["reason"] == "app_setup"
    assert accounts(api, owner) == []


def test_linkedin_not_set_up_or_not_a_member(api, linkedin, monkeypatch):
    owner, stranger = register(api), register(api)
    url = f"{SOCIAL}/workspaces/{owner.workspace_id}/connect/linkedin"
    assert api.post(url, headers=stranger.headers).status_code in (403, 404)
    assert api.post(url).status_code == 401
    monkeypatch.setattr(settings, "LINKEDIN_CLIENT_ID", "")
    assert api.post(url, headers=owner.headers).status_code == 503


def test_linkedin_plan_full_at_callback(api, linkedin, monkeypatch):
    """The plan filled up while the person was on LinkedIn's site."""
    from app.api.v1 import social_accounts

    owner = register(api)
    state = start(api, owner)["state"]
    real = social_accounts.resolve_features

    async def full(*args):
        plan = await real(*args)

        class Limit:
            enabled, limit = True, 0
        return {**plan, "max_social_accounts": Limit}

    monkeypatch.setattr(social_accounts, "resolve_features", full)
    assert finish(api, state=state, code="c") == {"platform": "linkedin", "connected": "0", "reason": "plan_limit"}
    assert accounts(api, owner) == []


def test_facebook_pages_and_instagram_are_still_connected(api, monkeypatch):
    monkeypatch.setattr(settings, "META_APP_ID", "m")
    monkeypatch.setattr(settings, "META_APP_SECRET", "s")

    async def answer(value):
        return value

    monkeypatch.setattr(meta_oauth, "exchange_code_for_token", lambda code: answer({"access_token": "u"}))
    monkeypatch.setattr(meta_oauth, "fetch_user_id", lambda token: answer("77"))
    monkeypatch.setattr(meta_oauth, "fetch_user_pages", lambda token: answer([
        {"id": "p1", "name": "Bakery", "access_token": "pt", "instagram_business_account": {"id": "i1", "username": "bakery"}},
        {"id": "p2", "name": "No token"}]))
    owner = register(api)
    assert finish(api, "facebook", state=start(api, owner, "facebook")["state"], code="c") == {"connected": "2"}
    assert {(a["platform"], a["account_name"]) for a in accounts(api, owner)} == {
        ("facebook", "Bakery"), ("instagram", "@bakery")}


# ── X ──────────────────────────────────────────────────────────────────
@pytest.fixture()
def x(monkeypatch):
    monkeypatch.setattr(settings, "X_CLIENT_ID", "x-client")
    monkeypatch.setattr(settings, "X_CLIENT_SECRET", "x-secret")

    class Fake:
        status = 200
        scope = "tweet.read tweet.write users.read media offline.access"

        def __init__(self):
            self.forms: list = []

        def __call__(self, request: httpx.Request) -> httpx.Response:
            if request.url.path == "/2/oauth2/token":
                assert request.headers["authorization"] == "Basic " + base64.b64encode(b"x-client:x-secret").decode()
                self.forms.append(dict(httpx.QueryParams(request.content.decode())))
                n = len(self.forms)
                return httpx.Response(self.status, json={
                    "access_token": f"access-{n}", "refresh_token": f"refresh-{n}", "expires_in": 7200, "scope": self.scope})
            return httpx.Response(200, json={"data": {"id": "501", "username": "aura", "name": "Aura"}})

    fake, real_async, real = Fake(), httpx.AsyncClient, httpx.Client
    monkeypatch.setattr(x_oauth.httpx, "AsyncClient", lambda **kw: real_async(transport=httpx.MockTransport(fake), **kw))
    monkeypatch.setattr(x_oauth.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(fake), **kw))
    return fake


def x_account(api, actor) -> dict:
    assert finish(api, "x", state=start(api, actor, "x")["state"], code="c") == {"platform": "x", "connected": "1"}
    (account,) = accounts(api, actor)
    return account


def test_x_is_connected_with_pkce(api, x, db_exec):
    owner = register(api)
    asked = start(api, owner, "x")
    assert asked["redirect_uri"].startswith("http://127.0.0.1:") and "offline.access" in asked["scope"].split()
    finish(api, "x", state=asked["state"], code="c1")
    verifier = x.forms[0]["code_verifier"]
    assert len(verifier) >= 43 and asked["code_challenge_method"] == "S256"
    assert base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode() == asked["code_challenge"]

    (account,) = accounts(api, owner)
    assert (account["platform"], account["account_name"], account["token_expires_at"]) == ("x", "@aura", None)
    access, refresh = db_exec("SELECT access_token_encrypted, refresh_token_encrypted FROM social_accounts WHERE id = :i",
                              i=account["id"]).one()
    assert (decrypt_token(access), decrypt_token(refresh)) == ("access-1", "refresh-1")


def test_x_cancelled_or_missing_permission(api, x):
    owner = register(api)
    assert finish(api, "x", state=start(api, owner, "x")["state"], error="access_denied")["reason"] == "denied"
    x.scope = "tweet.read users.read offline.access"
    assert finish(api, "x", state=start(api, owner, "x")["state"], code="c")["reason"] == "app_setup"
    assert accounts(api, owner) == []


def expire(db_exec, account_id):
    past = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    db_exec("UPDATE social_accounts SET platform_metadata = platform_metadata || jsonb_build_object("
            "'access_expires_at', CAST(:p AS text)) WHERE id = :i", p=past, i=account_id)


def test_x_login_is_renewed_before_posting(api, x, db_exec, monkeypatch):
    used = []
    monkeypatch.setattr(XAdapter, "publish", lambda self, **kw: used.append(kw["access_token"]) or {"platform_post_id": "9"})
    owner = register(api)
    account = x_account(api, owner)

    def post():
        job = publish_now(api, owner, approved_post(api, owner), [account["id"]])[account["id"]]
        assert run_job(job)["status"] == "published"

    post()                                  # still valid: used as it is
    expire(db_exec, account["id"])
    post()                                  # expired: renewed
    post()                                  # the new one was saved
    assert used == ["access-1", "access-2", "access-2"]
    assert x.forms[-1] == {"grant_type": "refresh_token", "refresh_token": "refresh-1"}
    refresh = db_exec("SELECT refresh_token_encrypted FROM social_accounts WHERE id = :i", i=account["id"]).scalar()
    assert decrypt_token(refresh) == "refresh-2"


def test_x_refused_renewal_asks_to_reconnect(api, x, db_exec):
    owner = register(api)
    account = x_account(api, owner)
    expire(db_exec, account["id"])
    x.status = 400
    post_id = approved_post(api, owner)
    assert run_job(publish_now(api, owner, post_id, [account["id"]])[account["id"]])["status"] == "failed"
    assert "Reconnect the X account" in jobs_by_account(api, owner, post_id)[account["id"]]["error_message"]
    assert accounts(api, owner)[0]["needs_reauth"] is True


def test_same_post_never_goes_to_two_x_accounts(api):
    owner = register(api)
    ids = [make_account(api, owner, platform="x")["id"] for _ in range(2)]
    post_id = approved_post(api, owner)
    check = api.post(f"/api/v1/posts/{post_id}/validate", json={"social_account_ids": ids}, headers=owner.headers).json()
    assert check["ok"] is False and all("several accounts" in r["errors"][0] for r in check["results"])
    r = api.post(f"/api/v1/posts/{post_id}/publish-now", json={"social_account_ids": ids}, headers=owner.headers)
    assert r.status_code == 400 and "several accounts" in r.json()["detail"]
    assert run_job(publish_now(api, owner, post_id, ids[:1])[ids[0]])["status"] == "published"
