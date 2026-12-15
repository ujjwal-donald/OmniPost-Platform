"""Website contact form against the real API and database (migration 0013)."""
import uuid

import pytest

from app.services import email as mailer

from .test_client_approvals import API, _set_setting
from .test_email import _send, _to, empty_outbox  # noqa: F401 (autouse fixture)

URL = f"{API}/public/contact"


def _set_inbox(db_exec, address):
    db_exec(
        "INSERT INTO platform_settings (key, value, value_type, description) "
        "VALUES ('contact_inbox_email', to_jsonb(CAST(:v AS text)), 'string', '') "
        "ON CONFLICT (key) DO UPDATE SET value = to_jsonb(CAST(:v AS text))",
        v=address,
    )


@pytest.fixture(autouse=True)
def room_for_many_requests(database, db_exec):
    """Every test shares one IP address here."""
    _set_setting(db_exec, "contact_requests_per_hour_per_ip", 100)
    yield
    _set_setting(db_exec, "contact_requests_per_hour_per_ip", 5)
    _set_inbox(db_exec, "")


def _body(**over):
    data = {"kind": "early_access", "name": "Riya Shah", "email": f"{uuid.uuid4().hex[:8]}@Example.com",
            "company": "Spice Route", "message": "We manage 12 brands. Can we try it?", "website": ""}
    data.update(over)
    return data


def _rows(db_exec, email):
    return db_exec("SELECT kind, name, email, company, message, ip_address FROM contact_requests "
                   "WHERE email = :e", e=email.lower()).all()


def test_message_is_stored_and_answer_reveals_nothing(api, db_exec):
    body = _body()
    r = api.post(URL, json=body)
    assert r.status_code == 202, r.text
    assert r.json() == {"ok": True}
    assert r.headers["cache-control"] == "no-store"
    rows = _rows(db_exec, body["email"])
    assert len(rows) == 1
    kind, name, email, company, message, ip = rows[0]
    assert (kind, name, email, company) == ("early_access", "Riya Shah", body["email"].lower(), "Spice Route")
    assert message.startswith("We manage 12 brands")
    assert ip


def test_honeypot_looks_like_success_but_stores_nothing(api, db_exec):
    body = _body(website="http://spam.example")
    r = api.post(URL, json=body)
    assert r.status_code == 202
    assert _rows(db_exec, body["email"]) == []


def test_invalid_message_is_refused(api, db_exec):
    body = _body(email="nope", message="")
    r = api.post(URL, json=body)
    assert r.status_code == 422


def test_team_is_emailed_when_an_inbox_is_set(api, db_exec):
    _set_inbox(db_exec, "team@example.com")
    body = _body(kind="contact", message="Please call me about https://evil.example")
    assert api.post(URL, json=body).status_code == 202
    mailer.SENT.clear()
    _send()
    mails = [m for m in _to("team@example.com") if m.kind == "contact_request"]
    assert len(mails) == 1
    mail = mails[0]
    assert mail.reply_to == body["email"].lower()
    assert "Question from Riya Shah" in mail.subject
    assert "https://evil.example" not in mail.text


def test_no_email_when_no_inbox_is_set(api, db_exec):
    body = _body()
    assert api.post(URL, json=body).status_code == 202
    mailer.SENT.clear()
    _send()
    assert not [m for m in mailer.SENT if m.kind == "contact_request"]


def test_hourly_limit_per_address(api, db_exec):
    _set_setting(db_exec, "contact_requests_per_hour_per_ip", 1)
    codes = [api.post(URL, json=_body()).status_code for _ in range(3)]
    assert 429 in codes


def test_sign_up_stores_when_the_terms_were_accepted(api, db_exec):
    email = f"{uuid.uuid4().hex[:10]}@example.com"
    refused = api.post(f"{API}/auth/register", json={"email": email, "password": "password123", "full_name": "No Box"})
    assert refused.status_code == 422
    ok = api.post(f"{API}/auth/register", json={"email": email, "password": "password123", "full_name": "Box",
                                                "accept_terms": True})
    assert ok.status_code == 201, ok.text
    accepted, version = db_exec("SELECT terms_accepted_at, terms_version FROM users WHERE email = :e",
                                e=email).one()
    assert accepted is not None
    assert version
