"""Client memory: the rules and past comments of a brand (docs/client_memory_plan.md, stage 1)."""
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest

from app.services.client_memory import MAX_RULES

from .conftest import make_staff, register
from .test_client_approvals import API, contact, decide, draft, generous_public_limit, submit, team, token_of  # noqa: F401
from .test_plan_features import assert_blocked, set_override

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
def released(database, db_exec):
    """The feature is off for everyone until it is released."""
    db_exec("UPDATE features SET global_enabled = true WHERE key = 'client_memory'")
    yield
    db_exec("UPDATE features SET global_enabled = false WHERE key = 'client_memory'")


def url(brand_id, path=""):
    return f"{API}/brands/{brand_id}/memory{path}"


def memory(api, actor, brand_id):
    r = api.get(url(brand_id), headers=actor.headers)
    assert r.status_code == 200, r.text
    return r.json()


def add_rule(api, actor, brand_id, rule="Never show prices", **extra):
    return api.post(url(brand_id, "/rules"), json={"rule": rule, **extra}, headers=actor.headers)


def client_asks(api, t, note="Please remove the price", post_id=None, contact_id=None) -> str:
    """Send a post to the client, who asks for changes. Returns the post."""
    post_id = post_id or draft(api, t.writer, t.brand_id)
    sent = submit(api, t.owner, post_id, assign_to_contact_id=contact_id or contact(api, t))
    assert sent.status_code == 200, sent.text
    r = decide(api, token_of(sent.json()["approval_link"]["url"]), "request_changes", note=note)
    assert r.status_code == 200, r.text
    return post_id


# ── Comments ──────────────────────────────────────────────────────────
def test_client_and_manager_comments_are_remembered_with_their_wording(api):
    t = team(api)
    post_id = client_asks(api, t)
    # Edited since: the comment still shows what the client was looking at.
    r = api.patch(f"{API}/posts/{post_id}", headers=t.writer.headers, json={
        "caption": "Fresh sweets for Diwali", "platform_targets": {"instagram": {"caption": "Only on Instagram"}}})
    assert r.status_code == 200, r.text
    submit(api, t.writer, post_id)
    assert api.post(f"{API}/posts/{post_id}/reject", json={"reason": "Logo is too small"},
                    headers=t.priya.headers).status_code == 200

    m = memory(api, t.writer, t.brand_id)
    newest, first = m["comments"]
    assert (newest["words"], newest["said_by"], newest["from_client"]) == ("Logo is too small", "Priya Shah", False)
    assert newest["wording"] == [{"platforms": [], "text": "Fresh sweets for Diwali"},
                                 {"platforms": ["instagram"], "text": "Only on Instagram"}]
    assert (first["words"], first["said_by"], first["from_client"]) == ("Please remove the price", "Ramesh Patel", True)
    assert first["wording"] == [{"platforms": [], "text": "Diwali offer: 20% off all sweets"}]
    assert first["post_id"] == post_id and first["post_title"] == "Diwali offer" and first["has_rule"] is False
    assert m["comments_total"] == 2 and m["can_hide"] is False


def test_the_apps_own_notes_are_not_comments(api):
    t = team(api)
    post_id = draft(api, t.writer, t.brand_id)
    submit(api, t.writer, post_id, assign_to_user_id=t.priya.user_id)
    api.patch(f"{API}/posts/{post_id}/assignee", json={"assign_to_user_id": t.amit.user_id}, headers=t.owner.headers)
    assert api.post(f"{API}/posts/{post_id}/withdraw", headers=t.writer.headers).status_code == 200
    submit(api, t.writer, post_id)
    assert api.post(f"{API}/posts/{post_id}/approve", headers=t.priya.headers).status_code == 200
    api.patch(f"{API}/posts/{post_id}", json={"caption": "Changed after approval"}, headers=t.writer.headers)
    logs = api.get(f"{API}/posts/{post_id}/history", headers=t.writer.headers).json()
    assert sum(bool(h["rejection_reason"]) for h in logs) >= 3     # the app did write its notes
    assert memory(api, t.writer, t.brand_id)["comments"] == []


def test_old_comments_and_comments_from_before_the_wording_was_kept(api, db_exec):
    t = team(api)
    post_id = client_asks(api, t)
    db_exec("DELETE FROM change_request_texts WHERE approval_log_id IN "
            "(SELECT id FROM approval_logs WHERE post_id = :p)", p=post_id)
    assert memory(api, t.writer, t.brand_id)["comments"][0]["wording"] is None
    db_exec("UPDATE approval_logs SET created_at = :then WHERE post_id = :p",
            then=datetime.now(timezone.utc) - timedelta(days=400), p=post_id)
    m = memory(api, t.writer, t.brand_id)
    assert m["comments"] == [] and m["comments_total"] == 1         # over a year old: only in the full list
    everything = api.get(url(t.brand_id, "/comments"), headers=t.writer.headers).json()
    assert everything["total"] == 1 and everything["items"][0]["words"] == "Please remove the price"


def test_the_full_list_has_pages_and_a_search(api):
    t = team(api)
    who = contact(api, t)
    for note in ("Remove the price", "100% wrong logo", "Use Hindi"):
        client_asks(api, t, note=note, contact_id=who)

    def find(**params):
        r = api.get(url(t.brand_id, "/comments"), params=params, headers=t.writer.headers)
        assert r.status_code == 200, r.text
        return [c["words"] for c in r.json()["items"]], r.json()["total"]

    assert find(limit=2) == (["Use Hindi", "100% wrong logo"], 3)
    assert find(limit=2, page=2) == (["Remove the price"], 3)
    assert find(q="PRICE") == (["Remove the price"], 1)
    assert find(q="0%") == (["100% wrong logo"], 1)                 # % is a character here, not "anything"
    assert find(q="ramesh")[1] == 3
    assert find(q="nothing like it") == ([], 0)


def test_a_deleted_post_takes_its_comments_but_not_its_rules(api):
    t = team(api)
    post_id = client_asks(api, t)
    log_id = memory(api, t.writer, t.brand_id)["comments"][0]["log_id"]
    assert add_rule(api, t.writer, t.brand_id, source_log_id=log_id).status_code == 201
    assert api.delete(f"{API}/posts/{post_id}", headers=t.writer.headers).status_code == 200
    m = memory(api, t.writer, t.brand_id)
    assert m["comments_total"] == 0
    assert m["rules"][0]["source_words"] == "Please remove the price" and m["rules"][0]["source_log_id"] is None


def test_hiding_a_comment(api, db_exec):
    t = team(api)
    post_id = client_asks(api, t, note="Call me on 98765 43210")
    log_id = memory(api, t.writer, t.brand_id)["comments"][0]["log_id"]
    add_rule(api, t.writer, t.brand_id, source_log_id=log_id)
    path = url(t.brand_id, f"/comments/{log_id}/hide")
    assert api.post(path, headers=t.writer.headers).status_code == 403
    assert api.post(path, headers=t.priya.headers).status_code == 200
    m = memory(api, t.priya, t.brand_id)
    assert m["comments_total"] == 0 and m["rules"][0]["source_words"] is None
    assert add_rule(api, t.priya, t.brand_id, "From a hidden one", source_log_id=log_id).status_code == 404
    assert api.post(path, headers=t.priya.headers).status_code == 404
    # The approval record is evidence: it keeps every word.
    logs = api.get(f"{API}/posts/{post_id}/history", headers=t.writer.headers).json()
    assert any(h["rejection_reason"] == "Call me on 98765 43210" for h in logs)

    # A comment from before the wording was kept has no row yet: it can be hidden all the same.
    old = client_asks(api, t, note="An older one", contact_id=contact(api, t, name="Neha"))
    db_exec("DELETE FROM change_request_texts WHERE approval_log_id IN "
            "(SELECT id FROM approval_logs WHERE post_id = :p)", p=old)
    log_id = memory(api, t.priya, t.brand_id)["comments"][0]["log_id"]
    assert api.post(url(t.brand_id, f"/comments/{log_id}/hide"), headers=t.owner.headers).status_code == 200
    assert memory(api, t.priya, t.brand_id)["comments_total"] == 0


# ── Rules ─────────────────────────────────────────────────────────────
def test_a_rule_from_a_comment_takes_the_name_and_words_from_it(api):
    t = team(api)
    client_asks(api, t)
    log_id = memory(api, t.writer, t.brand_id)["comments"][0]["log_id"]
    r = add_rule(api, t.writer, t.brand_id, "  Never show\n prices ", source_log_id=log_id, asked_by_name="Somebody else")
    assert r.status_code == 201, r.text
    rule = r.json()
    assert rule["rule"] == "Never show prices" and rule["asked_by_name"] == "Ramesh Patel"
    assert rule["source_words"] == "Please remove the price" and rule["asked_on"]
    assert rule["created_by_name"] == "Wanda Writer"
    assert memory(api, t.writer, t.brand_id)["comments"][0]["has_rule"] is True


def test_who_may_change_a_rule(api):
    t = team(api)
    by_owner = add_rule(api, t.owner, t.brand_id, asked_by_name="Ramesh", asked_on="2026-03-12").json()
    by_writer = add_rule(api, t.writer, t.brand_id, "Festival posts in Hindi").json()
    assert by_owner["can_edit"] and by_owner["asked_on"] == "2026-03-12"
    shown = {r["id"]: r["can_edit"] for r in memory(api, t.writer, t.brand_id)["rules"]}
    assert shown == {by_owner["id"]: False, by_writer["id"]: True}

    def patch(actor, saved, **body):
        return api.patch(url(t.brand_id, f"/rules/{saved['id']}"), json=body, headers=actor.headers)

    assert patch(t.writer, by_owner, rule="Prices are fine").status_code == 403
    assert api.delete(url(t.brand_id, f"/rules/{by_owner['id']}"), headers=t.writer.headers).status_code == 403
    assert patch(t.writer, by_writer, rule="Festival posts in Marathi").json()["rule"] == "Festival posts in Marathi"
    changed = patch(t.priya, by_writer, asked_by_name="Neha").json()
    assert (changed["rule"], changed["asked_by_name"], changed["created_by_name"]) == \
        ("Festival posts in Marathi", "Neha", "Wanda Writer")
    assert patch(t.priya, by_writer, rule="never show PRICES").status_code == 409        # someone saved it already
    assert patch(t.priya, by_writer, rule="Festival posts in marathi").status_code == 200   # its own text is no clash
    assert patch(t.priya, by_writer, rule=None).status_code == 422
    assert api.delete(url(t.brand_id, f"/rules/{by_writer['id']}"), headers=t.writer.headers).status_code == 200
    assert api.delete(url(t.brand_id, f"/rules/{by_writer['id']}"), headers=t.writer.headers).status_code == 404


@pytest.mark.parametrize("body", [
    {"rule": "   "}, {"rule": "x" * 201}, {}, {"rule": "Ok", "asked_on": "2999-01-01"}, {"rule": "Ok", "asked_by_name": "x" * 121}])
def test_a_rule_that_is_not_one_is_refused(api, body):
    owner = register(api)
    brand = api.post(f"{API}/workspaces/{owner.workspace_id}/brands", json={"name": "B"}, headers=owner.headers).json()
    assert api.post(url(brand["id"], "/rules"), json=body, headers=owner.headers).status_code == 422


def test_thirty_rules_at_most_even_when_two_people_save_at_once(api):
    t = team(api)
    for i in range(MAX_RULES - 1):
        assert add_rule(api, t.owner, t.brand_id, f"Rule {i}").status_code == 201
    with ThreadPoolExecutor(4) as pool:
        got = [r.status_code for r in pool.map(lambda i: add_rule(api, t.owner, t.brand_id, f"Last {i}"), range(4))]
    assert sorted(got) == [201, 409, 409, 409]
    assert "Remove one first" in add_rule(api, t.owner, t.brand_id, "One more").json()["detail"]
    assert len(memory(api, t.owner, t.brand_id)["rules"]) == MAX_RULES


# ── Who can see it ────────────────────────────────────────────────────
def test_nothing_crosses_to_another_workspace_or_brand(api):
    t = team(api)
    client_asks(api, t)
    rule = add_rule(api, t.owner, t.brand_id).json()
    log_id = memory(api, t.owner, t.brand_id)["comments"][0]["log_id"]
    stranger = register(api, "Stranger")
    calls = [("GET", "", None), ("GET", "/comments", None), ("POST", "/rules", {"rule": "Mine now"}),
             ("PATCH", f"/rules/{rule['id']}", {"rule": "Mine now"}), ("DELETE", f"/rules/{rule['id']}", None),
             ("POST", f"/comments/{log_id}/hide", None)]
    for method, path, body in calls:
        r = api.request(method, url(t.brand_id, path), json=body, headers=stranger.headers)
        assert r.status_code == 404, (method, path, r.text)
        assert api.request(method, url(t.brand_id, path), json=body).status_code == 401

    # Their own brand, someone else's ids; and another brand of the same workspace.
    theirs = api.post(f"{API}/workspaces/{stranger.workspace_id}/brands", json={"name": "Theirs"},
                      headers=stranger.headers).json()["id"]
    second = api.post(f"{API}/workspaces/{t.ws}/brands", json={"name": "Second"}, headers=t.owner.headers).json()["id"]
    for who, brand_id in ((stranger, theirs), (t.owner, second)):
        assert memory(api, who, brand_id)["rules"] == [] and memory(api, who, brand_id)["comments"] == []
        for method, path, body in calls[3:]:
            assert api.request(method, url(brand_id, path), json=body, headers=who.headers).status_code == 404
        assert add_rule(api, who, brand_id, source_log_id=log_id).status_code == 404
    assert memory(api, t.owner, t.brand_id)["rules"][0]["rule"] == "Never show prices"


def test_off_means_hidden_but_nothing_is_lost(api, db_exec):
    t = team(api)
    add_rule(api, t.owner, t.brand_id)
    set_override(db_exec, t.owner, "client_memory", enabled=False)
    assert_blocked(api.get(url(t.brand_id), headers=t.owner.headers), "feature_disabled", "client_memory")
    assert_blocked(add_rule(api, t.owner, t.brand_id, "Another"), "feature_disabled", "client_memory")
    client_asks(api, t)      # asking for changes works as before, and is kept for later
    set_override(db_exec, t.owner, "client_memory", enabled=True)
    m = memory(api, t.owner, t.brand_id)
    assert len(m["rules"]) == 1 and m["comments"][0]["wording"]


def test_rules_stay_out_of_what_clients_and_staff_see(api, db_exec):
    from sqlalchemy import create_engine, text
    from sqlalchemy.exc import ProgrammingError

    from .conftest import _sync_url

    t = team(api)
    secret = f"Never mention {uuid.uuid4().hex}"
    add_rule(api, t.owner, t.brand_id, secret)
    post_id = draft(api, t.writer, t.brand_id)
    sent = submit(api, t.owner, post_id, assign_to_contact_id=contact(api, t)).json()
    page = api.post(f"{API}/public/approval/view", json={"token": token_of(sent["approval_link"]["url"])})
    assert page.status_code == 200 and secret not in page.text
    logged = db_exec("SELECT count(*), bool_or(changes::text LIKE :s) FROM audit_events WHERE workspace_id = :w "
                     "AND entity_type = 'ClientRule'", s=f"%{secret}%", w=t.ws).one()
    assert logged[0] == 1 and logged[1] is False

    staff = make_staff(db_exec, register(api, "Staff"))
    seen = api.get(f"{API}/admin/posts/{post_id}", headers=staff.headers)
    assert seen.status_code == 200 and secret not in seen.text
    engine = create_engine(_sync_url())
    try:
        for table in ("client_rules", "change_request_texts"):
            with engine.connect() as conn, pytest.raises(ProgrammingError, match="permission denied"):
                conn.execute(text("SET ROLE omnipost_admin"))
                conn.execute(text(f"SELECT 1 FROM {table}"))
    finally:
        engine.dispose()


def test_erasing_a_contact_says_where_their_name_still_is(api):
    t = team(api)
    who = contact(api, t)
    client_asks(api, t, contact_id=who)
    add_rule(api, t.owner, t.brand_id, asked_by_name="ramesh patel")
    r = api.delete(f"{API}/brands/{t.brand_id}/contacts/{who}", params={"forget": True}, headers=t.owner.headers)
    assert r.status_code == 200, r.text
    assert "still names them in 1 rule and 1 comment" in r.json()["message"]
    nobody = contact(api, t, name="Neha")
    r = api.delete(f"{API}/brands/{t.brand_id}/contacts/{nobody}", params={"forget": True}, headers=t.owner.headers)
    assert r.json()["message"] == "Contact removed. Their phone and email were erased."


def test_a_rule_does_not_touch_an_approval(api):
    t = team(api)
    post_id = draft(api, t.writer, t.brand_id)
    submit(api, t.writer, post_id)
    assert api.post(f"{API}/posts/{post_id}/approve", headers=t.priya.headers).status_code == 200
    add_rule(api, t.owner, t.brand_id)
    assert api.get(f"{API}/posts/{post_id}", headers=t.writer.headers).json()["status"] == "approved"
