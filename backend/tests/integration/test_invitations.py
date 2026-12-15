"""Team invitations by email: the whole journey, who may do what, and the
attacks they must withstand (app/services/invitations.py)."""
import hashlib
import re
import threading
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from app.services import email as mailer

from .conftest import Actor, register
from .test_client_approvals import API, _set_setting
from .test_email import _send, _to, empty_outbox  # noqa: F401 (autouse fixture)
from .test_plan_features import add_member, assert_blocked, set_override

PW = "a-good-password-1"


@pytest.fixture(autouse=True)
def room_for_many_requests(database, db_exec):
    """Every test shares one IP address here."""
    _set_setting(db_exec, "invitation_requests_per_minute_per_ip", 1000)
    yield
    _set_setting(db_exec, "invitation_requests_per_minute_per_ip", 60)


def new_email() -> str:
    return f"{uuid.uuid4().hex[:10]}@example.com"


def invite(api, actor, email, role="member", ws=None):
    return api.post(f"{API}/workspaces/{ws or actor.workspace_id}/invitations", json={"email": email, "role": role},
                    headers=actor.headers)


def listing(api, actor, ws=None):
    r = api.get(f"{API}/workspaces/{ws or actor.workspace_id}/invitations", headers=actor.headers)
    assert r.status_code == 200, r.text
    return r.json()


def token_for(email: str) -> str:
    """The secret from the newest email: the only place it exists."""
    mailer.SENT.clear()
    _send()
    mail = [m for m in _to(email) if m.kind == "team_invitation"][-1]
    return re.search(r"/join#(\S+)", mail.text).group(1)


def invited(api, owner, email=None, role="member") -> tuple[str, str]:
    email = email or new_email()
    r = invite(api, owner, email, role)
    assert r.status_code == 202, r.text
    return email, token_for(email)


def view(api, token):
    return api.post(f"{API}/invitations/view", json={"token": token})


def join(api, token, name="Rahul Verma", **extra):
    api.cookies.clear()
    body = {"token": token, "full_name": name, "password": PW, "accept_terms": True, **extra}
    return api.post(f"{API}/invitations/join", json=body)


def accept(api, token, actor):
    return api.post(f"{API}/invitations/accept", json={"token": token}, headers=actor.headers)


def decline(api, token, stop=False):
    return api.post(f"{API}/invitations/decline", json={"token": token, "stop": stop})


def actor_from(body) -> Actor:
    return Actor(headers={"Authorization": f"Bearer {body['access_token']}"}, user_id=body["user"]["id"],
                 email=body["user"]["email"], workspace_id="")


def workspaces(api, actor) -> list[dict]:
    return api.get(f"{API}/workspaces", headers=actor.headers).json()


def members(api, owner) -> dict[str, str]:
    rows = api.get(f"{API}/workspaces/{owner.workspace_id}/members", headers=owner.headers).json()
    return {m["email"]: m["role"] for m in rows}


def self_approval(api, owner) -> bool:
    return next(w for w in workspaces(api, owner) if w["id"] == owner.workspace_id)["allow_self_approval"]


def notes(api, actor, ws) -> list[dict]:
    return api.get(f"{API}/workspaces/{ws}/notifications", headers=actor.headers).json()["items"]


def _forget_requests() -> None:
    import redis

    from app.config import settings
    r = redis.Redis.from_url(settings.REDIS_URL)
    for key in r.scan_iter("rl:inv:ip:*"):
        r.delete(key)


# ── The journey ────────────────────────────────────────────────────────
def test_new_person_joins_the_team_and_gets_no_workspace_of_their_own(api, db_exec):
    owner = register(api, "Priya Sharma")
    email, token = invited(api, owner)
    shown = view(api, token)
    assert shown.status_code == 200 and shown.headers["cache-control"] == "no-store"
    assert shown.headers["referrer-policy"] == "no-referrer"
    assert shown.json()["account"] == "new" and shown.json()["email"] == email
    assert shown.json()["invited_by"] == "Priya Sharma" and shown.json()["role"] == "member"

    r = join(api, token)
    assert r.status_code == 201, r.text
    rahul = actor_from(r.json())
    assert rahul.email == email
    assert [w["id"] for w in workspaces(api, rahul)] == [owner.workspace_id]     # exactly one, and not theirs
    assert db_exec("SELECT count(*) FROM workspaces WHERE owner_id = :u", u=rahul.user_id).scalar() == 0
    assert members(api, owner)[email] == "member"
    assert db_exec("SELECT email_verified_at FROM users WHERE id = :u", u=rahul.user_id).scalar() is not None
    # Signed in for real: the password works too.
    assert api.post(f"{API}/auth/login", json={"email": email, "password": PW}).status_code == 200
    assert listing(api, owner)["items"] == []
    # The link works once; a second tap is told so, and nothing happens.
    assert view(api, token).json()["code"] == "already_joined"
    assert join(api, token).status_code == 409


def test_new_person_must_agree_to_the_terms_like_any_sign_up(api, db_exec):
    owner = register(api, "Priya Sharma")
    email, token = invited(api, owner)
    refused = join(api, token, accept_terms=False)
    assert refused.status_code == 422
    assert "Terms of Service" in refused.text
    assert view(api, token).json()["account"] == "new"          # the link is still usable
    r = join(api, token)
    assert r.status_code == 201, r.text
    accepted, version = db_exec("SELECT terms_accepted_at, terms_version FROM users WHERE email = :e",
                                e=email).one()
    assert accepted is not None
    assert version


def test_second_person_switches_the_two_person_rule_on_once_and_the_owner_is_told(api, db_exec):
    owner = register(api, "Priya Sharma")
    assert self_approval(api, owner) is True
    email, token = invited(api, owner)
    assert self_approval(api, owner) is True          # inviting is not joining
    assert join(api, token).status_code == 201
    assert self_approval(api, owner) is False
    note = notes(api, owner, owner.workspace_id)[0]
    assert note["type"] == "invitation_accepted" and "Posts now need approval" in note["message"]
    assert db_exec("SELECT count(*) FROM audit_events WHERE workspace_id = :w "
                   "AND changes->>'reason' = 'automatic: second member joined'", w=owner.workspace_id).scalar() == 1
    # The owner turns it back on; a third person leaves that choice alone.
    api.patch(f"{API}/workspaces/{owner.workspace_id}", json={"allow_self_approval": True}, headers=owner.headers)
    assert join(api, invited(api, owner)[1], "Anita Rao").status_code == 201
    assert self_approval(api, owner) is True


def test_existing_login_joins_and_keeps_their_own_workspace(api, db_exec):
    owner, anita = register(api, "Priya Sharma"), register(api, "Anita Rao")
    _, token = invited(api, owner, anita.email, "admin")
    assert view(api, token).json()["account"] == "existing"
    r = accept(api, token, anita)
    assert r.status_code == 200 and r.json()["workspace_id"] == owner.workspace_id
    assert members(api, owner)[anita.email] == "admin"
    assert {w["id"] for w in workspaces(api, anita)} == {owner.workspace_id, anita.workspace_id}
    assert db_exec("SELECT email_verified_at FROM users WHERE id = :u", u=anita.user_id).scalar() is not None


def test_decline_tells_the_team_and_can_be_undone_by_inviting_again(api):
    owner = register(api, "Priya Sharma")
    email, token = invited(api, owner)
    assert decline(api, token).status_code == 200
    assert view(api, token).status_code == 404 and join(api, token).status_code == 404
    [row] = listing(api, owner)["items"]
    assert row["status"] == "declined" and notes(api, owner, owner.workspace_id)[0]["type"] == "invitation_declined"
    assert api.post(f"{API}/workspaces/{owner.workspace_id}/invitations/{row['id']}/resend",
                    headers=owner.headers).status_code == 409
    _, again = invited(api, owner, email)
    assert [r["status"] for r in listing(api, owner)["items"]] == ["waiting"]    # the old answer is not shown twice
    assert join(api, again).status_code == 201


def test_email_words_and_delivery_state(api, db_exec):
    owner = register(api, "Priya Sharma")
    api.patch(f"{API}/workspaces/{owner.workspace_id}", json={"name": "Bright Studio"}, headers=owner.headers)
    email = new_email()
    assert invite(api, owner, email, "admin").status_code == 202
    assert [r["delivery"] for r in listing(api, owner)["items"]] == ["sending"]
    _send()
    [mail] = _to(email)
    assert mail.subject == "Priya Sharma invited you to Bright Studio" and mail.reply_to is None
    assert "as a manager" in mail.text and "7 days" in mail.text and "don't forward it" in mail.text
    assert owner.email not in mail.text
    assert [r["delivery"] for r in listing(api, owner)["items"]] == ["sent"]
    db_exec("UPDATE email_outbox SET status = 'failed' WHERE to_email = :e", e=email)
    assert [r["delivery"] for r in listing(api, owner)["items"]] == ["failed"]
    # Nothing readable is kept: no secret, no body.
    row = db_exec("SELECT token_hash FROM workspace_invitations WHERE email = :e", e=email).one()
    secret = re.search(r"/join#(\S+)", mail.text).group(1)
    assert secret != row.token_hash and len(row.token_hash) == 64


def test_typed_names_are_never_links_in_an_invitation(api):
    owner = register(api, "http://evil.example/me")
    api.patch(f"{API}/workspaces/{owner.workspace_id}", json={"name": "Pay www.evil.example now"},
              headers=owner.headers)
    email = new_email()
    invite(api, owner, email)
    _send()
    [mail] = _to(email)
    assert "evil.example" not in mail.text + mail.subject + mailer._as_html(mail.text)
    assert len(re.findall(r'href="', mailer._as_html(mail.text))) == 1


# ── The secret goes to the inbox only ──────────────────────────────────
def test_no_api_ever_returns_the_link(api):
    owner = register(api)
    email = new_email()
    created = invite(api, owner, email)
    token = token_for(email)
    row = listing(api, owner)["items"][0]
    again = api.post(f"{API}/workspaces/{owner.workspace_id}/invitations/{row['id']}/resend", headers=owner.headers)
    newer = token_for(email)
    everything = created.text + again.text + str(listing(api, owner)) + view(api, newer).text
    assert token not in everything and newer not in everything and "join#" not in everything


def test_resend_and_invite_again_kill_the_old_link(api):
    owner = register(api)
    email, first = invited(api, owner)
    row = listing(api, owner)["items"][0]
    r = api.post(f"{API}/workspaces/{owner.workspace_id}/invitations/{row['id']}/resend", headers=owner.headers)
    assert r.status_code == 202
    second = token_for(email)
    assert view(api, first).status_code == 404 and view(api, second).status_code == 200
    _, third = invited(api, owner, email, "admin")
    assert view(api, second).status_code == 404 and view(api, third).json()["role"] == "admin"
    assert len(listing(api, owner)["items"]) == 1


def test_opening_the_link_changes_nothing(api):
    owner = register(api)
    email, token = invited(api, owner)
    for _ in range(3):
        assert view(api, token).status_code == 200
    assert join(api, token).status_code == 201


# ── Both the link and the login ────────────────────────────────────────
def test_an_existing_login_needs_the_link_and_being_signed_in(api):
    owner, anita, mallory = register(api), register(api, "Anita"), register(api, "Mallory")
    _, token = invited(api, owner, anita.email)
    # The link alone: no signing in, no choosing a new password for her.
    assert api.post(f"{API}/invitations/accept", json={"token": token}).status_code == 401
    r = join(api, token)
    assert r.status_code == 409 and r.json()["code"] == "sign_in"
    assert api.post(f"{API}/auth/login", json={"email": anita.email, "password": PW}).status_code == 401
    # The link and somebody else's login.
    r = accept(api, token, mallory)
    assert r.status_code == 403 and r.json()["code"] == "wrong_account"
    # Her login without the link.
    assert accept(api, "x" * 43, anita).status_code == 404
    assert anita.email not in members(api, owner)
    assert accept(api, token, anita).status_code == 200


def test_the_address_comes_from_the_invitation_not_the_request(api):
    owner = register(api)
    email, token = invited(api, owner)
    victim = new_email()
    r = join(api, token, email=victim)
    assert r.status_code == 201 and r.json()["user"]["email"] == email
    assert api.post(f"{API}/auth/login", json={"email": victim, "password": PW}).status_code == 401


def test_somebody_who_took_the_address_first_cannot_join(api):
    """Sign-up does not check addresses. The squatter has the login but not
    the link; the real person takes it back and the squatter is out at once."""
    owner = register(api)
    squatter = register(api, "Not Rahul")
    _, token = invited(api, owner, squatter.email)
    assert accept(api, "y" * 43, squatter).status_code == 404
    assert api.post(f"{API}/auth/forgot-password", json={"email": squatter.email}).status_code == 200
    mailer.SENT.clear()
    _send()
    reset = re.search(r"/set-password\?token=(\S+)", _to(squatter.email)[-1].text).group(1)
    assert api.post(f"{API}/auth/set-password", json={"token": reset, "password": PW}).status_code == 200
    # The squatter's access token had up to 30 minutes left; it is refused now.
    assert api.get(f"{API}/auth/me", headers=squatter.headers).status_code == 401
    rahul = actor_from(api.post(f"{API}/auth/login", json={"email": squatter.email, "password": PW}).json())
    assert accept(api, token, rahul).status_code == 200
    assert accept(api, token, squatter).status_code == 401
    assert api.get(f"{API}/workspaces/{owner.workspace_id}/members", headers=squatter.headers).status_code == 401


def test_pressing_join_again_after_a_lost_answer_finishes_and_changes_nothing(api, db_exec):
    owner, anita, mallory, staff = register(api), register(api, "Anita"), register(api), register(api)
    _, token = invited(api, owner, anita.email)
    first, again = accept(api, token, anita), accept(api, token, anita)
    assert first.status_code == again.status_code == 200 and first.json() == again.json()
    assert db_exec("SELECT count(*) FROM audit_events WHERE action = 'INVITE_ACCEPT' AND workspace_id = :w",
                   w=owner.workspace_id).scalar() == 1
    assert len([n for n in notes(api, owner, owner.workspace_id) if n["type"] == "invitation_accepted"]) == 1
    assert accept(api, token, mallory).status_code == 409
    # Not for someone who was taken out of the team since.
    db_exec("UPDATE users SET platform_role = 'super_admin' WHERE id = :u", u=staff.user_id)
    api.delete(f"{API}/admin/workspaces/{owner.workspace_id}/members/{anita.user_id}", params={"reason": "left"},
               headers=staff.headers)
    assert accept(api, token, anita).status_code == 409
    assert anita.email not in members(api, owner)


# ── Who may invite whom ────────────────────────────────────────────────
@pytest.fixture
def team(api):
    owner, manager, member = register(api, "Olivia"), register(api, "Priya"), register(api, "Wanda")
    assert add_member(api, owner, manager, "admin").status_code == 200
    assert add_member(api, owner, member).status_code == 200
    return owner, manager, member


def test_roles(api, team):
    owner, manager, member = team
    ws, stranger = owner.workspace_id, register(api)
    assert invite(api, owner, new_email(), "owner").status_code == 400
    assert invite(api, owner, new_email(), "admin").status_code == 202
    assert invite(api, manager, new_email(), "member", ws).status_code == 202
    assert invite(api, manager, new_email(), "admin", ws).status_code == 403
    assert invite(api, member, new_email(), "member", ws).status_code == 403
    assert invite(api, stranger, new_email(), "member", ws).status_code == 404      # doesn't exist for them
    assert api.post(f"{API}/workspaces/{ws}/invitations", json={"email": new_email()}).status_code == 401
    for actor, code in ((member, 403), (stranger, 404)):
        assert api.get(f"{API}/workspaces/{ws}/invitations", headers=actor.headers).status_code == code


def test_a_manager_sees_and_manages_member_invitations_only(api, team):
    owner, manager, member = team
    ws = owner.workspace_id
    boss, writer = new_email(), new_email()
    invite(api, owner, boss, "admin")
    invite(api, owner, writer, "member")
    ids = {r["email"]: r["id"] for r in listing(api, owner)["items"]}
    assert set(ids) == {boss, writer}
    assert [r["email"] for r in listing(api, manager, ws)["items"]] == [writer]
    for actor, expected in ((manager, 404), (member, 403)):
        assert api.delete(f"{API}/workspaces/{ws}/invitations/{ids[boss]}", headers=actor.headers).status_code == expected
        assert api.post(f"{API}/workspaces/{ws}/invitations/{ids[boss]}/resend",
                        headers=actor.headers).status_code == expected
    # Nor may a manager turn the owner's manager invitation into a member one.
    assert invite(api, manager, boss, "member", ws).status_code == 403
    assert view(api, token_for(boss)).json()["role"] == "admin"
    assert api.delete(f"{API}/workspaces/{ws}/invitations/{ids[writer]}", headers=manager.headers).status_code == 200
    # Somebody else's workspace can't be used to reach an invitation.
    other = register(api)
    assert api.delete(f"{API}/workspaces/{other.workspace_id}/invitations/{ids[boss]}",
                      headers=other.headers).status_code == 404


def test_cancel(api):
    owner = register(api)
    email, token = invited(api, owner)
    row = listing(api, owner)["items"][0]
    url = f"{API}/workspaces/{owner.workspace_id}/invitations/{row['id']}"
    assert api.delete(url, headers=owner.headers).status_code == 200
    assert listing(api, owner)["items"] == [] and view(api, token).status_code == 404
    assert join(api, token).status_code == 404 and api.delete(url, headers=owner.headers).status_code == 404
    _, again = invited(api, owner, email)
    assert join(api, again).status_code == 201
    row_id = api.get(f"{API}/workspaces/{owner.workspace_id}/invitations", headers=owner.headers).json()["items"]
    assert row_id == []


@pytest.mark.parametrize("change", ["demoted", "removed", "deactivated"])
def test_the_inviters_rights_are_checked_again_when_joining(api, team, db_exec, change):
    owner, manager, _ = team
    email = new_email()
    assert invite(api, manager, email, "member", owner.workspace_id).status_code == 202
    token = token_for(email)
    if change == "demoted":
        db_exec("UPDATE workspace_members SET role = 'member' WHERE user_id = :u AND workspace_id = :w",
                u=manager.user_id, w=owner.workspace_id)
    elif change == "removed":
        db_exec("DELETE FROM workspace_members WHERE user_id = :u AND workspace_id = :w",
                u=manager.user_id, w=owner.workspace_id)
    else:
        db_exec("UPDATE users SET is_active = false WHERE id = :u", u=manager.user_id)
    r = join(api, token)
    assert r.status_code == 409 and r.json()["code"] == "ask_again"
    assert db_exec("SELECT count(*) FROM users WHERE email = :e", e=email).scalar() == 0     # nothing half-done


def test_a_manager_invitation_needs_an_inviter_who_is_still_the_owner(api, team, db_exec):
    owner, manager, _ = team
    email, token = invited(api, owner, role="admin")
    db_exec("UPDATE workspace_members SET role = 'admin' WHERE user_id = :u AND workspace_id = :w",
            u=owner.user_id, w=owner.workspace_id)
    assert join(api, token).json()["code"] == "ask_again"


# ── No hints about who has an account ──────────────────────────────────
def test_the_same_answer_for_every_kind_of_address(api, db_exec):
    owner = register(api)
    plain, staff, inactive = register(api), register(api), register(api)
    db_exec("UPDATE users SET platform_role = 'super_admin' WHERE id = :u", u=staff.user_id)
    db_exec("UPDATE users SET is_active = false WHERE id = :u", u=inactive.user_id)
    answers = set()
    for email in (new_email(), plain.email, staff.email, inactive.email, plain.email.upper()):
        r = invite(api, owner, email)
        answers.add((r.status_code, r.json()["message"].replace(email.lower(), "X")))
    assert answers == {(202, "Invitation sent to X.")}
    assert {r["delivery"] for r in listing(api, owner)["items"]} == {"sending"}
    _send()
    assert {r["delivery"] for r in listing(api, owner)["items"]} == {"sent"}


def test_staff_and_deactivated_logins_can_never_join(api, db_exec):
    owner, staff, inactive = register(api), register(api), register(api)
    _, staff_token = invited(api, owner, staff.email)
    _, inactive_token = invited(api, owner, inactive.email)
    db_exec("UPDATE users SET platform_role = 'super_admin' WHERE id = :u", u=staff.user_id)
    db_exec("UPDATE users SET is_active = false WHERE id = :u", u=inactive.user_id)
    assert accept(api, staff_token, staff).status_code == 404
    assert accept(api, inactive_token, inactive).status_code == 401
    assert join(api, staff_token).status_code == 409 and join(api, inactive_token).status_code == 409
    assert set(members(api, owner)) == {owner.email}


def test_bad_links_all_look_the_same(api, db_exec):
    owner = register(api)
    email, expired = invited(api, owner)
    db_exec("UPDATE workspace_invitations SET expires_at = now() - interval '1 second' WHERE email = :e", e=email)
    other, cancelled = invited(api, owner)
    row = next(r for r in listing(api, owner)["items"] if r["email"] == other)
    api.delete(f"{API}/workspaces/{owner.workspace_id}/invitations/{row['id']}", headers=owner.headers)
    bodies = {view(api, t).text for t in ("z" * 43, expired, cancelled)}
    assert len(bodies) == 1 and all(view(api, t).status_code == 404 for t in ("z" * 43, expired, cancelled))
    assert join(api, expired).status_code == 404
    assert next(r for r in listing(api, owner)["items"] if r["email"] == email)["status"] == "expired"
    for junk in ("", "short", "a" * 500):
        assert view(api, junk).status_code == 422


# ── Limits ─────────────────────────────────────────────────────────────
def test_waiting_invitations_use_up_the_member_limit(api, db_exec):
    owner = register(api)
    set_override(db_exec, owner, "max_members", enabled=True, limit=3)
    first, _ = invited(api, owner)
    invited(api, owner)
    assert_blocked(invite(api, owner, new_email()), "limit_reached", "max_members")
    invited(api, owner, first)                        # sending one again takes no extra place
    row = next(r for r in listing(api, owner)["items"] if r["email"] == first)
    api.delete(f"{API}/workspaces/{owner.workspace_id}/invitations/{row['id']}", headers=owner.headers)
    invited(api, owner)                               # cancelling frees it
    db_exec("UPDATE workspace_invitations SET expires_at = now() - interval '1 minute' "
            "WHERE workspace_id = :w", w=owner.workspace_id)
    invited(api, owner)                               # so does expiring


def test_the_member_limit_is_checked_again_when_joining(api, db_exec):
    owner = register(api)
    email, token = invited(api, owner)
    set_override(db_exec, owner, "max_members", enabled=True, limit=1)
    assert_blocked(join(api, token), "limit_reached", "max_members")
    assert db_exec("SELECT count(*) FROM users WHERE email = :e", e=email).scalar() == 0
    set_override(db_exec, owner, "max_members", enabled=True, limit=2)
    assert join(api, token).status_code == 201


def test_sending_limits(api, db_exec):
    owner, other = register(api), register(api)
    _set_setting(db_exec, "max_invitations_per_workspace_per_day", 3)
    _set_setting(db_exec, "max_invitations_per_address_per_day", 2)
    try:
        email = new_email()
        assert invite(api, owner, email).status_code == 202
        assert invite(api, other, email).status_code == 202
        assert invite(api, owner, email).status_code == 429        # two today, from all workspaces together
        assert invite(api, owner, new_email()).status_code == 202
        assert invite(api, owner, new_email()).status_code == 202
        assert invite(api, owner, new_email()).status_code == 429  # three today for this workspace
        assert len(listing(api, owner)["items"]) == 3
    finally:
        _set_setting(db_exec, "max_invitations_per_workspace_per_day", 20)
        _set_setting(db_exec, "max_invitations_per_address_per_day", 5)


def test_over_the_daily_email_limit_the_owner_is_told(api, db_exec):
    owner = register(api)
    _set_setting(db_exec, "max_emails_per_workspace_per_day", 10)
    try:
        for _ in range(10):
            assert invite(api, owner, new_email()).status_code == 202
        r = invite(api, owner, new_email())
        assert r.status_code == 429 and "daily email limit" in r.json()["detail"]
    finally:
        _set_setting(db_exec, "max_emails_per_workspace_per_day", 200)


def test_ten_people_from_one_office_can_join(api, db_exec):
    owner = register(api)
    _set_setting(db_exec, "invitation_requests_per_minute_per_ip", 60)      # the real limit
    _forget_requests()
    tokens = [invited(api, owner)[1] for _ in range(10)]
    assert [join(api, t, f"Person {i}").status_code for i, t in enumerate(tokens)] == [201] * 10


def test_one_address_cannot_hammer_the_pages(api, db_exec):
    _set_setting(db_exec, "invitation_requests_per_minute_per_ip", 10)
    _forget_requests()
    codes = [view(api, "q" * 43).status_code for _ in range(12)]
    assert codes == [404] * 10 + [429] * 2
    _forget_requests()


def test_one_link_accepts_ten_tries_an_hour(api):
    owner, anita, mallory = register(api), register(api), register(api)
    _, token = invited(api, owner, anita.email)
    codes = [accept(api, token, mallory).status_code for _ in range(12)]
    assert codes == [403] * 10 + [429] * 2


def test_stop_all_invitations(api, db_exec):
    owner, other = register(api), register(api)
    email, token = invited(api, owner)
    assert decline(api, token, stop=True).status_code == 200
    mailer.SENT.clear()
    assert invite(api, other, email).status_code == 202          # the same answer as always
    _send()
    assert _to(email) == []
    assert [r["delivery"] for r in listing(api, other)["items"]] == ["failed"]
    stored = db_exec("SELECT email_hash FROM invitation_opt_outs").scalars().all()
    assert stored and all(email not in h and len(h) == 64 for h in stored)
    # It also works on a link that is no longer open, and twice.
    second, old = invited(api, owner)
    row = next(r for r in listing(api, owner)["items"] if r["email"] == second)
    api.delete(f"{API}/workspaces/{owner.workspace_id}/invitations/{row['id']}", headers=owner.headers)
    assert decline(api, old).status_code == 404
    assert decline(api, old, stop=True).status_code == 200 and decline(api, old, stop=True).status_code == 200


# ── Suspended, email off, already there ────────────────────────────────
def test_a_suspended_workspace_neither_invites_nor_takes_people_in(api, db_exec):
    owner = register(api)
    email, token = invited(api, owner)
    anita = register(api)
    _, hers = invited(api, owner, anita.email)
    db_exec("UPDATE workspaces SET status = 'suspended', suspended_reason = 'test' WHERE id = :w",
            w=owner.workspace_id)
    assert invite(api, owner, new_email()).status_code == 403
    assert join(api, token).status_code == 403 and accept(api, hers, anita).status_code == 403
    db_exec("UPDATE workspaces SET status = 'active', suspended_reason = NULL WHERE id = :w", w=owner.workspace_id)
    assert join(api, token).status_code == 201


def test_without_email_nothing_can_be_invited_and_the_screen_is_told(api, monkeypatch):
    owner = register(api)
    monkeypatch.setattr(mailer.settings, "EMAIL_BACKEND", "off")
    assert invite(api, owner, new_email()).status_code == 503
    page = listing(api, owner)
    assert page["email_enabled"] is False and page["direct_add_allowed"] is True


def test_already_a_member(api, team):
    owner, manager, member = team
    assert invite(api, owner, member.email).status_code == 400
    # Added another way while the invitation was waiting: it stops working.
    late = register(api)
    _, token = invited(api, owner, late.email, "admin")
    assert add_member(api, owner, late).status_code == 200
    assert listing(api, owner)["items"] == []
    assert accept(api, token, late).status_code == 404
    assert members(api, owner)[late.email] == "member"       # their role is not changed by it


@pytest.mark.parametrize("added_by", ["owner", "staff", "invitation"])
def test_an_unused_link_never_lets_a_removed_person_back_in(api, db_exec, added_by):
    owner, late, staff = register(api), register(api), register(api)
    db_exec("UPDATE users SET platform_role = 'super_admin' WHERE id = :u", u=staff.user_id)
    _, token = invited(api, owner, late.email)
    url = f"{API}/admin/workspaces/{owner.workspace_id}/members"
    if added_by == "owner":
        assert add_member(api, owner, late).status_code == 200
    elif added_by == "staff":
        r = api.post(url, json={"email": late.email, "reason": "asked"}, headers=staff.headers)
        assert r.status_code == 201, r.text
    else:
        assert accept(api, token, late).status_code == 200
    r = api.delete(f"{url}/{late.user_id}", params={"reason": "left the company"}, headers=staff.headers)
    assert r.status_code == 200, r.text
    assert accept(api, token, late).status_code in (404, 409)
    assert late.email not in members(api, owner) and listing(api, owner)["items"] == []
    # Deliberately invited again, they can come back.
    assert accept(api, invited(api, owner, late.email)[1], late).status_code == 200


def test_removing_someone_voids_an_invitation_made_while_they_were_a_member(api, db_exec):
    owner, late, staff = register(api), register(api), register(api)
    db_exec("UPDATE users SET platform_role = 'super_admin' WHERE id = :u", u=staff.user_id)
    assert add_member(api, owner, late).status_code == 200
    db_exec("INSERT INTO workspace_invitations (id, workspace_id, email, role, token_hash, invited_by_user_id, expires_at) "
            "VALUES (gen_random_uuid(), :w, :e, 'member', :h, :o, now() + interval '1 day')",
            w=owner.workspace_id, e=late.email, o=owner.user_id, h=hashlib.sha256(("k" * 43).encode()).hexdigest())
    assert api.delete(f"{API}/admin/workspaces/{owner.workspace_id}/members/{late.user_id}",
                      params={"reason": "left"}, headers=staff.headers).status_code == 200
    assert accept(api, "k" * 43, late).status_code == 404


def test_staff_can_switch_the_old_way_of_adding_off(api, db_exec):
    owner, late, staff = register(api), register(api), register(api)
    db_exec("UPDATE users SET platform_role = 'super_admin' WHERE id = :u", u=staff.user_id)
    # The API creates this row when it starts; the test app skips that.
    db_exec("INSERT INTO platform_settings (key, value, value_type, description) "
            "VALUES ('allow_direct_member_add', 'true', 'boolean', '') ON CONFLICT (key) DO NOTHING")

    def switch(on):
        r = api.patch(f"{API}/admin/settings/allow_direct_member_add", headers=staff.headers,
                      json={"value": on, "reason": "invitation emails work"})
        assert r.status_code == 200, r.text
        assert [s["value"] for s in r.json() if s["key"] == "allow_direct_member_add"] == [on]

    switch(False)
    try:
        r = add_member(api, owner, late)
        assert r.status_code == 403 and "invitation" in r.json()["detail"]
        assert listing(api, owner)["direct_add_allowed"] is False
        assert late.email not in members(api, owner)
    finally:
        switch(True)
    assert add_member(api, owner, late).status_code == 200


# ── Two things at the same moment ──────────────────────────────────────
def _together(*calls):
    results, barrier = [None] * len(calls), threading.Barrier(len(calls))

    def run(i, call):
        barrier.wait()
        results[i] = call()

    threads = [threading.Thread(target=run, args=(i, c)) for i, c in enumerate(calls)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
        assert not t.is_alive(), "deadlock"
    return results


def test_join_twice_at_once(api):
    owner = register(api)
    email, token = invited(api, owner)
    body = {"token": token, "full_name": "Rahul", "password": PW, "accept_terms": True}
    codes = sorted(r.status_code for r in _together(*[lambda: api.post(f"{API}/invitations/join", json=body)] * 4))
    assert codes == [201, 409, 409, 409]
    assert list(members(api, owner)).count(email) == 1


def test_two_people_for_the_last_place(api, db_exec):
    owner = register(api)
    a, b = invited(api, owner)[1], invited(api, owner)[1]
    set_override(db_exec, owner, "max_members", enabled=True, limit=2)

    def go(token):
        return lambda: api.post(f"{API}/invitations/join", json={"token": token, "full_name": "X", "password": PW, "accept_terms": True})

    assert sorted(r.status_code for r in _together(go(a), go(b))) == [201, 403]
    assert len(members(api, owner)) == 2


def test_join_against_cancel_and_resend(api):
    for other in ("cancel", "resend"):
        owner = register(api)
        email, token = invited(api, owner)
        row = listing(api, owner)["items"][0]
        url = f"{API}/workspaces/{owner.workspace_id}/invitations/{row['id']}"
        joined, managed = _together(
            lambda: api.post(f"{API}/invitations/join", json={"token": token, "full_name": "X", "password": PW, "accept_terms": True}),
            (lambda: api.delete(url, headers=owner.headers)) if other == "cancel"
            else (lambda: api.post(url + "/resend", headers=owner.headers)))
        # Exactly one of them happened.
        assert (joined.status_code, managed.status_code) in ((201, 409), (404, 200), (404, 202)), (joined.text, managed.text)
        assert (email in members(api, owner)) == (joined.status_code == 201)


def test_inviting_the_same_person_twice_at_once(api):
    owner = register(api)
    email = new_email()
    codes = [r.status_code for r in _together(*[lambda: invite(api, owner, email)] * 3)]
    assert codes == [202, 202, 202] and len(listing(api, owner)["items"]) == 1


# ── Records, staff, database rules ─────────────────────────────────────
def test_everything_is_in_the_audit_trail(api, db_exec):
    owner = register(api)
    email, token = invited(api, owner)
    row = listing(api, owner)["items"][0]
    api.post(f"{API}/workspaces/{owner.workspace_id}/invitations/{row['id']}/resend", headers=owner.headers)
    join(api, token_for(email))
    _, no = invited(api, owner)
    decline(api, no)
    gone, _ = invited(api, owner)
    row = next(r for r in listing(api, owner)["items"] if r["email"] == gone)
    api.delete(f"{API}/workspaces/{owner.workspace_id}/invitations/{row['id']}", headers=owner.headers)
    actions = db_exec("SELECT action::text FROM audit_events WHERE workspace_id = :w AND entity_type = "
                      "'WorkspaceInvitation' ORDER BY created_at", w=owner.workspace_id).scalars().all()
    assert actions == ["INVITE", "INVITE", "INVITE_ACCEPT", "INVITE", "INVITE_DECLINE", "INVITE", "INVITE_CANCEL"]


def test_staff_see_waiting_invitations_but_never_the_secret(api, db_exec, database):
    from sqlalchemy import create_engine, text
    from sqlalchemy.exc import ProgrammingError

    owner, staff = register(api, "Priya Sharma"), register(api)
    email, token = invited(api, owner)
    url = f"{API}/admin/workspaces/{owner.workspace_id}/invitations"
    assert api.get(url, headers=owner.headers).status_code == 404
    db_exec("UPDATE users SET platform_role = 'super_admin' WHERE id = :u", u=staff.user_id)
    r = api.get(url, headers=staff.headers)
    assert r.status_code == 200, r.text
    assert [(i["email"], i["role"], i["invited_by"]) for i in r.json()] == [(email, "member", "Priya Sharma")]
    assert "token" not in r.text
    engine = create_engine(database)
    for sql in ("SELECT token_hash FROM workspace_invitations", "SELECT * FROM invitation_opt_outs",
                "UPDATE workspace_invitations SET role = 'admin'", "DELETE FROM workspace_invitations",
                "UPDATE users SET email_verified_at = now()"):
        with engine.connect() as conn:
            conn.execute(text("SET ROLE omnipost_admin"))
            with pytest.raises(ProgrammingError, match="permission denied"):
                conn.execute(text(sql))
    engine.dispose()


def test_the_database_itself_refuses_an_owner_invitation(api, db_exec):
    from sqlalchemy.exc import IntegrityError

    owner = register(api)
    with pytest.raises(IntegrityError):
        db_exec("INSERT INTO workspace_invitations (id, workspace_id, email, role, token_hash, expires_at) VALUES "
                "(gen_random_uuid(), :w, 'a@example.com', 'owner', :h, now())", w=owner.workspace_id, h=uuid.uuid4().hex)


# ── Signing out at once ────────────────────────────────────────────────
def test_sign_out_everywhere_is_immediate_and_signing_in_again_works(api, db_exec):
    person, staff = register(api), register(api)
    db_exec("UPDATE users SET platform_role = 'super_admin' WHERE id = :u", u=staff.user_id)
    r = api.post(f"{API}/admin/users/{person.user_id}/force-logout", json={"reason": "lost phone"},
                 headers=staff.headers)
    assert r.status_code == 200, r.text
    assert api.get(f"{API}/auth/me", headers=person.headers).status_code == 401
    assert api.get(f"{API}/auth/me", headers=staff.headers).status_code == 200
    for _ in range(3):     # no moment in which a brand-new session is refused
        again = actor_from(api.post(f"{API}/auth/login", json={"email": person.email, "password": "password123"}).json())
        assert api.get(f"{API}/auth/me", headers=again.headers).status_code == 200


def test_tokens_issued_before_this_release_still_obey(api, db_exec):
    import jwt

    from app.config import settings
    person = register(api)
    claims = jwt.decode(person.headers["Authorization"][7:], options={"verify_signature": False})
    del claims["iat_ms"]
    claims["aud"], claims["iss"] = settings.JWT_AUDIENCE, settings.JWT_ISSUER
    old = {"Authorization": "Bearer " + jwt.encode(claims, settings.SECRET_KEY, algorithm=settings.JWT_ALGORITHM)}
    assert api.get(f"{API}/auth/me", headers=old).status_code == 200
    db_exec("UPDATE users SET sessions_valid_after = now() + interval '1 second' WHERE id = :u", u=person.user_id)
    assert api.get(f"{API}/auth/me", headers=old).status_code == 401


@pytest.mark.parametrize("signed_in_before", [True, False])      # a reset link, a first-setup link
def test_a_password_link_staff_created_does_not_verify_the_address(api, db_exec, signed_in_before):
    person, staff = register(api), register(api)
    if signed_in_before:
        assert api.post(f"{API}/auth/login", json={"email": person.email, "password": "password123"}).status_code == 200
    db_exec("UPDATE users SET platform_role = 'super_admin' WHERE id = :u", u=staff.user_id)
    r = api.post(f"{API}/admin/users/{person.user_id}/setup-link", json={"reason": "forgot"}, headers=staff.headers)
    token = r.json()["setup_link"].split("token=")[1]
    assert api.post(f"{API}/auth/set-password", json={"token": token, "password": PW}).status_code == 200
    assert db_exec("SELECT email_verified_at FROM users WHERE id = :u", u=person.user_id).scalar() is None


def test_finished_invitations_are_forgotten(api, db_exec):
    from app.workers.tasks.email import cleanup_invitations

    owner = register(api)
    old, _ = invited(api, owner)
    fresh, _ = invited(api, owner)
    db_exec("UPDATE workspace_invitations SET expires_at = :t WHERE email = :e",
            t=datetime.now(timezone.utc) - timedelta(days=91), e=old)
    assert cleanup_invitations.apply().get()["deleted"] >= 1
    left = db_exec("SELECT email FROM workspace_invitations WHERE workspace_id = :w",
                   w=owner.workspace_id).scalars().all()
    assert left == [fresh]
