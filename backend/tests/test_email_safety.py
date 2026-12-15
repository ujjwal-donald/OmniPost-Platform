"""Words people typed (names, titles, brands) can never become a link in our
emails, or break or fake one (no database).

Mail apps turn web addresses into links by themselves, in the plain-text part
too, so it is not enough to leave out the <a> tag. Special characters are
written as escapes so they can be seen.
"""
import re
import uuid

import pytest

from app.services import email as mailer

OWN = mailer.settings.FRONTEND_URL.rstrip("/")

BAD = [
    "http://evil.example/login", "HTTPS://EVIL.EXAMPLE", "hxxp://evil.example", "ht\u200dtp://evil.example",
    "www.evil.example", "evil.example", "evil.example/login?x=1", "evil\uff0eexample", "evil\u3002example",
    "xn--e1awd7f.example", "\u092c\u0941\u0930\u093e.\u092d\u093e\u0930\u0924", "192.168.10.20",
    "mailto:a@evil.example", "a@evil.example", "x http://evil.example y", "(http://evil.example)",
    "evil\xad.example", "http://evil\u200b.example", "http:/\u200b/evil.example", "evil.\u200bexample",
    "http\uff1a//evil.example", "http:\uff0f\uff0fevil.example", "evil\uff20evil.example", "go.evil.example",
    "a.b.c.d", "1a.example", "evil.1example", "evil.example.",
    # Short and numeric domains must not slip through as "prices".
    "99.co", "1.in", "go.4.in", "x.1.in", "Rs.4.in", "1.5.in", "4.ai/x", "(99.co)", "9.tv.",
    OWN + "@evil.example/", OWN + ".evil.example/", OWN + "\\@evil.example", OWN + "/email/stop#x",
]

# A dot-like character directly between two characters of one word.
DOT = "[.\uff0e\u3002\uff61]"


def linkable(text: str) -> list[str]:
    """What a mail app could make clickable: a scheme, www., an @address, a
    dotted word that is not a plain number, or an IP address."""
    words = text.split()
    return [w for w in words if "://" in w or "\uff1a//" in w or "\uff0f\uff0f" in w or w.lower().startswith("www.")
            or re.search(r"\S[@\uff20]\S", w)
            or re.search(rf"\w{DOT}\w*[^\W\d]", w) or re.search(rf"[^\W\d]\w*{DOT}\w", w)
            or re.search(r"\d+\.\d+\.\d+\.\d+", w)]


def emails(bad: str):
    """Every email we write, with `bad` in every place a person can type."""
    to = mailer.Recipient("victim@client.example", bad)
    yield mailer.password_reset_email(to=to, link=f"{OWN}/set-password?token=t", hours=48)
    yield mailer.approval_email(to=to, headline=f"{bad} asked you to approve “{bad}” for {bad}.",
                                post_id=uuid.uuid4(), workspace_name=bad)
    for overdue, sender in ((True, bad), (False, None)):
        yield mailer.client_reminder_email(
            to=to, agency=bad, brand=bad, post_title=bad, when="6:00 pm IST, 28 Nov", overdue=overdue,
            sent_by=sender, sent_on="26 Nov", stop_url=f"{OWN}/email/stop#t")


def is_ours(word: str) -> bool:
    return (word in (f"{OWN}/settings", f"{OWN}/email/stop#t", f"{OWN}/set-password?token=t")
            or re.fullmatch(re.escape(OWN) + r"/posts/[0-9a-f-]{36}", word) is not None)


@pytest.mark.parametrize("bad", BAD, ids=ascii)
def test_typed_words_are_never_clickable(bad):
    for subject, text in emails(bad):
        hrefs = re.findall(r'href="([^"]*)"', mailer._as_html(text))
        assert hrefs and all(is_ours(h) for h in hrefs)
        found = linkable(text)
        assert [w for w in found if not is_ours(w)] == []
        assert any(is_ours(w) for w in found), "our own link must still be there"
        assert "://" not in subject and "www." not in subject.lower() and "@" not in subject


NASTY = ["Join Acme\nBcc: x@evil.example", "Join\r\nAcme", "Join\u2028Acme", "Join\x0bAcme", "Join\x00Acme",
         "Join\u2029Acme", "Join\x85Acme", "Join\u202eAcme", "J" * 900, "bad \ud800 half"]


@pytest.mark.parametrize("nasty", NASTY, ids=ascii)
def test_a_name_can_never_break_or_fake_an_email(nasty):
    for subject, text in emails(nasty):
        message = mailer.build_message(mailer.Outgoing("victim@client.example", nasty, subject, text))
        raw = message.as_bytes()
        assert message["Bcc"] is None and b"\nBcc:" not in raw
        assert len(subject) <= 160 and "\u202e" not in subject + text
        assert message["To"].addresses[0].addr_spec == "victim@client.example" and len(message["To"].addresses) == 1
    # Rows queued before this rule existed are safe to send too.
    old = mailer.build_message(mailer.Outgoing("victim@client.example", nasty, nasty, "Hello " + nasty))
    assert old["Bcc"] is None and len(old["To"].addresses) == 1
    old.as_bytes()


@pytest.mark.parametrize("bad", [OWN + "@evil.example/", OWN + ".evil.example/", OWN + "\\@evil.example",
                                 OWN + "evil", "http://evil.example", "javascript:alert(1)", "//evil.example",
                                 OWN + '/"onmouseover="x', OWN + "/<script>"], ids=ascii)
def test_only_our_own_addresses_become_links(bad):
    html = mailer._as_html(f"Open {bad} now")
    assert all(href.startswith(OWN + "/") for href in re.findall(r'href="([^"]*)"', html))
    assert 'onmouseover="' not in html and "<script" not in html


@pytest.mark.parametrize("name", [
    "Ramesh Patel", "Sunrise Bakery", "Dr. Rao & Sons", "Rs.500/- combo", "Flat 2.5% off", "Café 24/7",
    "O’Brien “Best”", "\u0930\u092e\u0947\u0936 \u092a\u091f\u0947\u0932",
    "\u0915\u094d\u200d\u0937\u0924\u094d\u0930\u093f\u092f", "\u0ba8\u0bbf\u0bb2\u0bbe",
    "\U0001f468\u200d\U0001f373 Chef", "A + B = C", "Diwali offer — 20% off!", "Wait… what?", "Buy 1/2 kg",
    "Collab with @auracoffee", "Sale (@fitzone) today", "50% off @ Pune",
], ids=ascii)
def test_ordinary_names_are_left_exactly_as_typed(name):
    assert mailer.clean(name) == name


def test_a_business_named_after_its_website_still_reads_the_same():
    cleaned = mailer.clean("Booking.com")
    assert cleaned != "Booking.com" and cleaned.replace("\u200b", "") == "Booking.com"
    assert mailer.clean(cleaned) == cleaned            # cleaning twice changes nothing
    assert mailer.clean("Booking.com", subject=True) == "Booking.com"


def test_clean():
    assert mailer.clean("  a \n  b ") == "a b" and mailer.clean(None) == ""
    assert mailer.clean("see http://evil.example now") == "see [link removed] now"
    assert len(mailer.clean("x" * 500)) == 80 and len(mailer.clean("x" * 500, limit=10)) == 10
    assert mailer.Recipient("a@b.example", "Ramesh Patel").first_name == "Ramesh"
    for name in ("http://evil.example Sam", "", None, "\u200b"):
        assert mailer.Recipient("a@b.example", name).first_name == "there"
