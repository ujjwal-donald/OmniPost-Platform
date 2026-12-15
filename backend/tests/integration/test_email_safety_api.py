"""The real attacks, through the real API: typed names can't put a link in
somebody's inbox (the rules themselves: tests/test_email_safety.py)."""
import re

from app.services import email as mailer

from .conftest import register
from .test_approval_deadlines import _run_reminders, _set_round
from .test_client_approvals import API, contact, draft, submit, team
from .test_email import _send, _to, empty_outbox  # noqa: F401 (autouse fixture)

OWN = mailer.settings.FRONTEND_URL.rstrip("/")
EVIL = "http://evil.example/login"


def _only_our_links(mail) -> None:
    """Nothing typed is clickable, in the subject, the text or the HTML."""
    message = mailer.build_message(mail)
    text = message.get_body(("plain",)).get_content()
    page = message.get_body(("html",)).get_content()
    assert all(link.startswith(OWN + "/") for link in re.findall(r"https?://\S+", text))
    assert re.findall(r'href="([^"]*)"', page) and all(
        href.startswith(OWN + "/") for href in re.findall(r'href="([^"]*)"', page))
    assert "evil.example" not in text + page + str(message["Subject"]) + str(message["To"])


def test_a_stranger_cannot_be_mailed_a_link_through_forgot_password(api):
    # Sign-up does not check that an address is yours, so this is all it took.
    victim = register(api, f"{EVIL} Support")
    assert api.post(f"{API}/auth/forgot-password", json={"email": victim.email}).status_code == 200
    _send()
    [mail] = _to(victim.email)
    _only_our_links(mail)
    assert mail.text.startswith("Hi there,") and "/set-password?token=" in mail.text   # still useful


def test_a_client_cannot_be_mailed_a_link_through_names(api, db_exec):
    t = team(api)
    api.patch(f"{API}/workspaces/{t.ws}", json={"name": f"Pay here {EVIL}", "email_client_reminders": True},
              headers=t.owner.headers)
    api.patch(f"{API}/brands/{t.brand_id}", json={"name": f"Sweets {EVIL}"}, headers=t.owner.headers)
    cid = contact(api, t, name=f"Ramesh {EVIL}", email="ramesh@client.example")
    post_id = draft(api, t.writer, t.brand_id)
    api.patch(f"{API}/posts/{post_id}", json={"title": f"Offer {EVIL}"}, headers=t.writer.headers)
    assert submit(api, t.writer, post_id, assign_to_contact_id=cid).status_code == 200
    _set_round(db_exec, post_id, due_in_hours=4)
    _run_reminders()
    _send()
    [to_client] = _to("ramesh@client.example")
    _only_our_links(to_client)
    assert "Sweets [link removed]" in to_client.subject and "/email/stop#" in to_client.text
    [to_sharer] = _to(t.writer.email)
    _only_our_links(to_sharer)


def test_a_manager_cannot_be_mailed_a_link_through_names(api):
    t = team(api)
    api.patch(f"{API}/workspaces/{t.ws}", json={"name": f"Acme {EVIL}"}, headers=t.owner.headers)
    post_id = draft(api, t.writer, t.brand_id)
    api.patch(f"{API}/posts/{post_id}", json={"title": f"Offer {EVIL}"}, headers=t.writer.headers)
    assert submit(api, t.writer, post_id, assign_to_user_id=t.priya.user_id).status_code == 200
    _send()
    [mail] = _to(t.priya.email)
    _only_our_links(mail)
    assert f"{OWN}/posts/{post_id}" in mail.text


def test_a_line_break_in_a_name_no_longer_loses_the_email(api, db_exec):
    t = team(api)
    api.patch(f"{API}/brands/{t.brand_id}", json={"name": "Sunrise\nBcc: x@evil.example"}, headers=t.owner.headers)
    post_id = draft(api, t.writer, t.brand_id)
    assert submit(api, t.writer, post_id, assign_to_user_id=t.priya.user_id).status_code == 200
    _send()
    [mail] = _to(t.priya.email)
    message = mailer.build_message(mail)        # raised ValueError before: never delivered
    assert message["Bcc"] is None and "\n" not in str(message["Subject"])
