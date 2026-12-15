"""Website contact form and sign-up consent: validation and email wording (no database)."""
import pytest
from pydantic import ValidationError

from app.api.v1.public_contact import ContactIn, _notification
from app.models import ContactRequest
from app.schemas.schemas import RegisterRequest


def _ok(**over):
    data = {"kind": "early_access", "name": "Riya", "email": "Riya@Example.com", "message": "We run 12 brands."}
    data.update(over)
    return ContactIn(**data)


def test_valid_message_is_trimmed_and_company_blank_becomes_none():
    m = _ok(name="  Riya  ", message="  hello  ", company="   ")
    assert m.name == "Riya"
    assert m.message == "hello"
    assert m.company is None
    assert m.website == ""


@pytest.mark.parametrize("field,value", [
    ("name", "   "),
    ("message", ""),
    ("email", "not-an-email"),
    ("kind", "sales"),
    ("name", "x" * 121),
    ("message", "x" * 4001),
    ("company", "x" * 161),
])
def test_invalid_fields_are_refused(field, value):
    with pytest.raises(ValidationError):
        _ok(**{field: value})


def test_header_injection_in_email_is_refused():
    with pytest.raises(ValidationError):
        _ok(email="a@example.com\r\nBcc: victim@example.com")


def test_team_email_never_carries_a_link_typed_by_the_sender():
    row = ContactRequest(kind="contact", name="Click www.evil.example", email="a@example.com",
                         company="evil.com", message="Visit https://evil.example/login now\nsecond line")
    subject, text = _notification(row)
    assert "Question from" in subject
    assert "https://evil.example" not in text
    assert "www.evil.example" not in text
    assert "[link removed]" in text
    assert "second line" in text
    assert "a@example.com" in text


def test_register_requires_agreeing_to_the_terms():
    base = {"email": "new@example.com", "password": "a-good-password-1", "full_name": "New Person"}
    with pytest.raises(ValidationError):
        RegisterRequest(**base)
    with pytest.raises(ValidationError):
        RegisterRequest(**base, accept_terms=False)
    assert RegisterRequest(**base, accept_terms=True).accept_terms is True
