"""The second step of staff sign-in: a code from a phone app, or a backup code."""
import time

import pytest

from app.services import second_step
from app.services.second_step import PERIOD, code_at

from .conftest import make_staff, register

API = "/api/v1"
AUTH = f"{API}/auth"
PASSWORD = "password123"


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    """Codes work once, so the tests move the phone's and the server's clock on by hand."""
    class Clock:
        now = float(int(time.time()) // PERIOD * PERIOD + 5)

        def next(self):
            self.now += PERIOD

        def code(self, secret, offset=0):
            return code_at(secret, int(self.now // PERIOD) + offset)
    c = Clock()
    monkeypatch.setattr(second_step.time, "time", lambda: c.now)
    return c


def staff_without_a_phone(api, db_exec, name="Sam Staff"):
    """Made staff just now: signed in with a password only."""
    actor = register(api, name)
    db_exec("UPDATE users SET platform_role = 'super_admin' WHERE id = :id", id=actor.user_id)
    return actor


def sign_in(api, email, code=None, password=PASSWORD):
    return api.post(f"{AUTH}/login", json={"email": email, "password": password, "code": code})


def bearer(r):
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def set_up(api, actor, clock):
    secret = api.post(f"{AUTH}/second-step/setup", json={"password": PASSWORD}, headers=actor.headers).json()["secret"]
    r = api.post(f"{AUTH}/second-step/enable", json={"code": clock.code(secret)}, headers=actor.headers)
    assert r.status_code == 200, r.text
    actor.headers = bearer(r)
    clock.next()
    return secret, r.json()["backup_codes"]


def overview(api, headers):
    return api.get(f"{API}/admin/overview", headers=headers).status_code


# ── Turning it on ──────────────────────────────────────────────────────
def test_a_password_alone_does_not_open_the_console(api, db_exec, clock):
    sam = staff_without_a_phone(api, db_exec)
    assert overview(api, sam.headers) == 403
    r = sign_in(api, sam.email)                               # nothing set up yet: in, but not in the console
    assert r.status_code == 200 and overview(api, bearer(r)) == 403
    assert api.get(f"{AUTH}/second-step", headers=sam.headers).json() == {
        "enabled_at": None, "passed": False, "backup_codes_left": 0}

    assert api.post(f"{AUTH}/second-step/setup", json={"password": "wrong"}, headers=sam.headers).status_code == 400
    setup = api.post(f"{AUTH}/second-step/setup", json={"password": PASSWORD}, headers=sam.headers).json()
    assert setup["otpauth_url"].startswith("otpauth://totp/") and setup["secret"] in setup["otpauth_url"]
    assert sign_in(api, sam.email).status_code == 200         # not on until the first code
    wrong = api.post(f"{AUTH}/second-step/enable", json={"code": "000000"}, headers=sam.headers)
    assert wrong.status_code == 400 and overview(api, sam.headers) == 403

    on = api.post(f"{AUTH}/second-step/enable", json={"code": clock.code(setup["secret"])}, headers=sam.headers)
    assert on.status_code == 200 and len(set(on.json()["backup_codes"])) == 10
    assert overview(api, bearer(on)) == 200
    assert overview(api, bearer(r)) == 401 and overview(api, sam.headers) == 401    # the other sessions ended
    assert api.get(f"{AUTH}/second-step", headers=bearer(on)).json()["backup_codes_left"] == 10
    row = db_exec("SELECT secret_encrypted, backup_code_hashes FROM staff_second_steps WHERE user_id = :u", u=sam.user_id).one()
    assert setup["secret"] not in row[0] and on.json()["backup_codes"][0] not in str(row[1])


def test_customers_have_no_second_step(api):
    owner = register(api)
    for method, path in (("get", ""), ("post", "/setup"), ("post", "/enable"), ("post", "/backup-codes")):
        body = {} if method == "get" else {"json": {"password": PASSWORD, "code": "123456"}}
        assert getattr(api, method)(f"{AUTH}/second-step{path}", headers=owner.headers, **body).status_code == 404
    assert sign_in(api, owner.email).status_code == 200


# ── Signing in ─────────────────────────────────────────────────────────
def test_signing_in_needs_a_fresh_code(api, db_exec, clock):
    sam = staff_without_a_phone(api, db_exec)
    secret, _ = set_up(api, sam, clock)
    api.cookies.clear()
    asked = sign_in(api, sam.email)
    assert asked.status_code == 401 and asked.json()["code"] == "second_step"
    assert "access_token" not in asked.text and "set-cookie" not in asked.headers      # no session of any kind
    assert "code" not in sign_in(api, sam.email, clock.code(secret), password="wrong-password").json()

    r = sign_in(api, sam.email, clock.code(secret))
    assert r.status_code == 200 and overview(api, bearer(r)) == 200
    again = sign_in(api, sam.email, clock.code(secret))
    assert again.status_code == 401 and again.json()["code"] == "second_step"          # each code works once
    assert sign_in(api, sam.email, clock.code(secret, -1)).status_code == 401          # nor an earlier one
    assert sign_in(api, sam.email, clock.code(secret, +1)).status_code == 200          # a phone slightly ahead
    clock.next(), clock.next(), clock.next()
    assert sign_in(api, sam.email, clock.code(secret, -2)).status_code == 401          # a minute old
    spaced = clock.code(secret)
    assert sign_in(api, sam.email, f"{spaced[:3]} {spaced[3:]}").status_code == 200


def test_the_session_keeps_it_and_a_password_session_never_gets_it(api, db_exec, clock):
    sam = staff_without_a_phone(api, db_exec)
    secret, _ = set_up(api, sam, clock)

    def refresh():
        return api.post(f"{AUTH}/refresh", headers={"X-CSRF-Token": api.cookies.get("csrf_token")})
    api.cookies.clear()
    assert sign_in(api, sam.email, clock.code(secret)).status_code == 200
    first = refresh()
    assert first.status_code == 200 and overview(api, bearer(first)) == 200
    assert overview(api, bearer(refresh())) == 200

    changed = api.post(f"{AUTH}/change-password", headers=bearer(first),
                       json={"current_password": PASSWORD, "new_password": "another-pass-1"})
    assert changed.status_code == 200 and overview(api, bearer(changed)) == 200

    api.cookies.clear()
    new = staff_without_a_phone(api, db_exec, "New Staff")
    assert sign_in(api, new.email).status_code == 200
    assert overview(api, bearer(refresh())) == 403
    api.cookies.clear()


def test_backup_codes_work_once_each_and_can_be_renewed(api, db_exec, clock):
    sam = staff_without_a_phone(api, db_exec)
    secret, codes = set_up(api, sam, clock)
    r = sign_in(api, sam.email, codes[0].upper().replace("-", " "))
    assert r.status_code == 200 and overview(api, bearer(r)) == 200
    assert sign_in(api, sam.email, codes[0]).status_code == 401
    assert api.get(f"{AUTH}/second-step", headers=bearer(r)).json()["backup_codes_left"] == 9

    url = f"{AUTH}/second-step/backup-codes"
    assert api.post(url, json={"code": "000000"}, headers=bearer(r)).status_code == 400
    fresh = api.post(url, json={"code": clock.code(secret)}, headers=bearer(r)).json()["backup_codes"]
    assert sign_in(api, sam.email, codes[1]).status_code == 401
    assert sign_in(api, sam.email, fresh[1]).status_code == 200


def test_guessing_codes_is_stopped(api, db_exec, clock, monkeypatch):
    sam = staff_without_a_phone(api, db_exec)
    secret, codes = set_up(api, sam, clock)
    answers = [sign_in(api, sam.email, f"{n:06d}").status_code for n in range(12)]
    assert set(answers) == {401, 429} and answers[-1] == 429
    assert sign_in(api, sam.email, clock.code(secret)).status_code == 429     # even the right one now
    assert sign_in(api, sam.email, codes[0]).status_code == 429

    # The counter can't be reached: no guessing in the meantime either.
    async def broken(*_):
        raise ConnectionError
    monkeypatch.setattr("app.core.rate_limit._hit", broken)
    assert sign_in(api, sam.email, clock.code(secret)).status_code == 503


# ── A new or lost phone ────────────────────────────────────────────────
def test_a_new_phone_needs_a_code_from_the_old_one(api, db_exec, clock):
    sam = staff_without_a_phone(api, db_exec)
    old, codes = set_up(api, sam, clock)
    url = f"{AUTH}/second-step/setup"
    assert api.post(url, json={"password": PASSWORD}, headers=sam.headers).status_code == 400
    r = api.post(url, json={"password": PASSWORD, "code": clock.code(old)}, headers=sam.headers)
    assert r.status_code == 200
    new = r.json()["secret"]
    clock.next()
    assert sign_in(api, sam.email, clock.code(new)).status_code == 401        # not moved until its first code
    assert sign_in(api, sam.email, clock.code(old)).status_code == 200
    moved = api.post(f"{AUTH}/second-step/enable", json={"code": clock.code(new)}, headers=sam.headers)
    assert moved.status_code == 200
    clock.next()
    assert sign_in(api, sam.email, clock.code(old)).status_code == 401
    assert sign_in(api, sam.email, codes[0]).status_code == 401               # the old backup codes too
    assert sign_in(api, sam.email, clock.code(new)).status_code == 200


def test_a_colleague_or_the_server_can_reset_it(api, db_exec, clock):
    from app import cli

    sam, boss = staff_without_a_phone(api, db_exec), make_staff(db_exec, register(api, "Bo Boss"))
    set_up(api, sam, clock)
    url, why = f"{API}/admin/users/{sam.user_id}", {"reason": "Lost phone, called and checked"}
    assert api.get(url, headers=boss.headers).json()["second_step_since"]
    r = api.post(f"{url}/second-step/reset", json=why, headers=boss.headers)
    assert r.status_code == 200, r.text
    assert r.json()["second_step_since"] is None and r.json()["sessions"] == []
    assert overview(api, sam.headers) == 401
    again = sign_in(api, sam.email)
    assert again.status_code == 200 and overview(api, bearer(again)) == 403   # sets up a new phone first
    assert api.post(f"{url}/second-step/reset", json=why, headers=boss.headers).status_code == 400
    assert api.post(f"{API}/admin/users/{boss.user_id}/second-step/reset", json=why, headers=boss.headers).status_code == 400
    trail = db_exec("SELECT changes::text, reason FROM audit_events WHERE entity_id = :u AND user_id = :b", u=sam.user_id, b=boss.user_id).all()
    assert any("second_step" in c and w == why["reason"] for c, w in trail)

    sam.headers = bearer(again)
    set_up(api, sam, clock)
    assert cli.main(["reset-second-step", sam.email]) == 0
    assert overview(api, sam.headers) == 401 and sign_in(api, sam.email).status_code == 200
    assert cli.main(["reset-second-step", sam.email]) == 1


def test_the_console_database_role_cannot_read_the_keys(api, db_exec):
    for column in ("secret_encrypted", "pending_secret_encrypted", "backup_code_hashes"):
        assert db_exec("SELECT has_column_privilege('omnipost_admin', 'staff_second_steps', :c, 'SELECT')", c=column).scalar() is False
    assert db_exec("SELECT has_table_privilege('omnipost_admin', 'staff_second_steps', 'INSERT, UPDATE')").scalar() is False


def test_codes_match_the_published_standard():
    """RFC 6238, appendix B (the last six digits of its SHA-1 values)."""
    secret = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
    for seconds, code in ((59, "287082"), (1111111109, "081804"), (1234567890, "005924"), (20000000000, "353130")):
        assert code_at(secret, seconds // PERIOD) == code
