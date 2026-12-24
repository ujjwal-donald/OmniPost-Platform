"""My profile: a person changes their own name and password (api/v1/auth.py)."""
import re

import pytest

from .conftest import register
from .test_client_approvals import API, team
from .test_email import _send, _to, empty_outbox  # noqa: F401 (autouse fixture)

OLD, NEW = "password123", "a-brand-new-password-1"      # OLD is what register() uses


def change(api, actor, current=OLD, new=NEW):
    return api.post(f"{API}/auth/change-password", json={"current_password": current, "new_password": new},
                    headers=actor.headers)


def login(api, email, password):
    api.cookies.clear()
    return api.post(f"{API}/auth/login", json={"email": email, "password": password})


def me(api, headers):
    return api.get(f"{API}/auth/me", headers=headers)


def refresh(api, cookie, csrf):
    return api.post(f"{API}/auth/refresh", headers={"Cookie": f"refresh_token={cookie}; csrf_token={csrf}", "X-CSRF-Token": csrf})


# ── Name ───────────────────────────────────────────────────────────────
def test_change_my_name_and_the_team_sees_it(api, db_exec):
    t = team(api)
    r = api.patch(f"{API}/auth/me", json={"full_name": "  Wanda Smith "}, headers=t.writer.headers)
    assert r.status_code == 200 and r.json()["full_name"] == "Wanda Smith"
    rows = api.get(f"{API}/workspaces/{t.ws}/members", headers=t.owner.headers).json()
    assert {m["email"]: m["full_name"] for m in rows}[t.writer.email] == "Wanda Smith"
    changes = db_exec("SELECT changes FROM audit_events WHERE entity_type = 'User' AND entity_id = :u "
                      "ORDER BY created_at DESC LIMIT 1", u=t.writer.user_id).scalar()
    assert changes == {"before": {"full_name": "Wanda Writer"}, "after": {"full_name": "Wanda Smith"}}
    # Another setting saved later leaves the name alone.
    assert api.patch(f"{API}/auth/me", json={"email_notifications": False}, headers=t.writer.headers).json()["full_name"] == "Wanda Smith"


@pytest.mark.parametrize("body", [
    {"full_name": "   "}, {"full_name": None}, {"full_name": "x" * 256},
    # Not the caller's to set here.
    {"email": "new@example.com"}, {"platform_role": "super_admin"}, {"is_active": False}, {"password_hash": "x"}, {"id": "x"},
])
def test_bad_or_forbidden_fields_are_refused(api, body):
    user = register(api, "Same Name")
    assert api.patch(f"{API}/auth/me", json=body, headers=user.headers).status_code == 422
    now = me(api, user.headers).json()
    assert (now["full_name"], now["email"], now["platform_role"]) == ("Same Name", user.email, None)


# ── Password ───────────────────────────────────────────────────────────
def test_change_password_keeps_this_device_and_signs_out_the_others(api, db_exec):
    user = register(api, "Priya Sharma")
    other = login(api, user.email, OLD)
    phone = {"Authorization": f"Bearer {other.json()['access_token']}"}
    phone_cookie = (other.cookies["refresh_token"], other.cookies["csrf_token"])
    assert me(api, phone).status_code == 200

    api.cookies.clear()
    r = change(api, user)
    assert r.status_code == 200, r.text
    assert "password" not in r.text and "refresh" not in r.text
    # This device goes on with what it was just given.
    here = {"Authorization": f"Bearer {r.json()['access_token']}"}
    assert me(api, here).status_code == 200
    assert refresh(api, r.cookies["refresh_token"], r.cookies["csrf_token"]).status_code == 200
    # Everything issued before is dead, at once.
    assert me(api, phone).status_code == 401 and me(api, user.headers).status_code == 401
    assert refresh(api, *phone_cookie).status_code == 401

    assert login(api, user.email, OLD).status_code == 401
    assert login(api, user.email, NEW).status_code == 200
    changes = db_exec("SELECT changes::text FROM audit_events WHERE entity_type = 'User' AND entity_id = :u "
                      "AND changes::text LIKE '%password%'", u=user.user_id).all()
    assert len(changes) == 1 and NEW not in changes[0][0] and OLD not in changes[0][0]


def test_the_owner_of_the_address_is_told(api):
    user = register(api, "Priya Sharma")
    assert change(api, user).status_code == 200
    _send()
    [mail] = [m for m in _to(user.email) if m.kind == "password_changed"]
    assert "was changed" in mail.subject and "http" not in mail.text
    assert NEW not in mail.text and OLD not in mail.text


def test_wrong_current_password_changes_nothing(api):
    user = register(api)
    r = change(api, user, current="not-my-password")
    assert r.status_code == 400 and r.json()["detail"] == "Your current password isn't right."
    assert me(api, user.headers).status_code == 200                 # still signed in
    assert login(api, user.email, OLD).status_code == 200
    _send()
    assert _to(user.email) == []


@pytest.mark.parametrize("new,code", [("short", 422), ("x" * 73, 422), ("é" * 37, 422), ("", 422), (OLD, 400)])
def test_new_password_rules(api, new, code):
    user = register(api)
    assert change(api, user, new=new).status_code == code
    assert login(api, user.email, OLD).status_code == 200


def test_guessing_is_stopped_even_with_the_right_password_afterwards(api):
    victim, bystander = register(api), register(api)
    codes = [change(api, victim, current=f"guess-number-{i}").status_code for i in range(6)]
    assert codes == [400] * 5 + [429]
    assert change(api, victim).status_code == 429
    assert login(api, victim.email, OLD).status_code == 200         # signing in still works
    assert change(api, bystander).status_code == 200                # and nobody else is held up


def test_signed_out_people_cannot_use_it(api):
    api.cookies.clear()
    body = {"current_password": OLD, "new_password": NEW}
    assert api.post(f"{API}/auth/change-password", json=body).status_code == 401
    assert api.patch(f"{API}/auth/me", json={"full_name": "X"}).status_code == 401


def test_a_reset_link_sent_earlier_stops_working(api):
    user = register(api)
    assert api.post(f"{API}/auth/forgot-password", json={"email": user.email}).status_code == 200
    _send()
    token = re.search(r"/set-password\?token=(\S+)", _to(user.email)[-1].text).group(1)
    assert change(api, user).status_code == 200
    r = api.post(f"{API}/auth/set-password", json={"token": token, "password": "someone-elses-choice"})
    assert r.status_code == 400
    assert login(api, user.email, NEW).status_code == 200
