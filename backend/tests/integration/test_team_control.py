"""The workspace owner changes roles and removes people (api/v1/workspaces.py):
who may do it, what happens to waiting work, and that access really ends."""
import uuid

import pytest

from .conftest import register
from .test_client_approvals import API, draft, history, notes, submit, team
from .test_email import empty_outbox  # noqa: F401 (autouse fixture)
from .test_invitations import accept, invite, invited, listing, members


def url(ws, person) -> str:
    return f"{API}/workspaces/{ws}/members/{getattr(person, 'user_id', person)}"


def set_role(api, actor, ws, person, role):
    return api.patch(url(ws, person), json={"role": role}, headers=actor.headers)


def remove(api, actor, ws, person):
    return api.delete(url(ws, person), headers=actor.headers)


def audit(db_exec, ws, action):
    return db_exec("SELECT user_email, changes, actor_platform_role FROM audit_events WHERE workspace_id = :w "
                   "AND entity_type = 'WorkspaceMember' AND action = :a ORDER BY created_at DESC",
                   w=ws, a=action).all()


def test_owner_makes_a_manager_who_can_then_approve_and_back(api, db_exec):
    t = team(api)
    post = draft(api, t.owner, t.brand_id)
    assert submit(api, t.owner, post).status_code == 200
    assert api.post(f"{API}/posts/{post}/approve", headers=t.writer.headers).status_code == 403
    r = set_role(api, t.owner, t.ws, t.writer, "admin")
    assert r.status_code == 200 and r.json()["message"] == "Wanda Writer is now a manager."
    # The right is read on every request: no new sign-in needed.
    assert api.post(f"{API}/posts/{post}/approve", headers=t.writer.headers).status_code == 200
    email, changes, staff = audit(db_exec, t.ws, "ROLE_CHANGE")[0]
    assert (email, staff) == (t.owner.email, None)
    assert changes == {"before": {"role": "member"}, "after": {"role": "admin", "member_email": t.writer.email}}

    assert set_role(api, t.owner, t.ws, t.writer, "member").status_code == 200
    second = draft(api, t.owner, t.brand_id)
    assert submit(api, t.owner, second).status_code == 200
    assert api.post(f"{API}/posts/{second}/approve", headers=t.writer.headers).status_code == 403


def test_same_role_changes_nothing(api, db_exec):
    t = team(api)
    r = set_role(api, t.owner, t.ws, t.writer, "member")
    assert r.status_code == 200 and "already a member" in r.json()["message"]
    assert audit(db_exec, t.ws, "ROLE_CHANGE") == []


@pytest.mark.parametrize("how", ["demoted", "removed"])
def test_posts_waiting_for_them_move_to_any_manager_at_once(api, how):
    t = team(api)
    mine, amits = draft(api, t.writer, t.brand_id), draft(api, t.writer, t.brand_id)
    assert submit(api, t.writer, mine, assign_to_user_id=t.priya.user_id).status_code == 200
    assert submit(api, t.writer, amits, assign_to_user_id=t.amit.user_id).status_code == 200
    r = set_role(api, t.owner, t.ws, t.priya, "member") if how == "demoted" else remove(api, t.owner, t.ws, t.priya)
    assert r.status_code == 200 and "1 post waiting for them can now be approved by any manager." in r.json()["message"]
    # No background job ran.
    post = api.get(f"{API}/posts/{mine}", headers=t.writer.headers).json()
    assert post["assigned_approver_id"] is None and post["status"] == "pending_approval"
    moved = next(h for h in history(api, t.writer, mine) if h["action"] == "reassigned")
    assert moved["actor_name"] == "System" and "Priya Shah can no longer approve" in moved["rejection_reason"]
    assert any(n["type"] == "assignment_released" for n in notes(api, t.writer, t.ws))
    # Someone else's reviewer is untouched.
    assert api.get(f"{API}/posts/{amits}", headers=t.writer.headers).json()["assigned_approver_id"] == t.amit.user_id
    assert api.post(f"{API}/posts/{mine}/approve", headers=t.amit.headers).status_code == 200


def test_only_that_workspaces_posts_move(api):
    """The same person can be a manager in two teams."""
    a, b = team(api), team(api)
    from .test_plan_features import add_member

    assert add_member(api, b.owner, a.priya, "admin").status_code == 200
    there = draft(api, b.writer, b.brand_id)
    assert submit(api, b.writer, there, assign_to_user_id=a.priya.user_id).status_code == 200
    assert remove(api, a.owner, a.ws, a.priya).status_code == 200
    assert api.get(f"{API}/posts/{there}", headers=b.writer.headers).json()["assigned_approver_id"] == a.priya.user_id
    assert members(api, b.owner)[a.priya.email] == "admin"


def test_removed_person_loses_access_at_once_and_their_work_stays(api, db_exec):
    t = team(api)
    post = draft(api, t.writer, t.brand_id)
    r = remove(api, t.owner, t.ws, t.writer)
    assert r.status_code == 200 and r.json()["message"] == "Wanda Writer was removed from the team."
    # Same login, still signed in: everything in this workspace is gone for them.
    for path in (f"/workspaces/{t.ws}/members", f"/workspaces/{t.ws}/brands", f"/posts/{post}", f"/workspaces/{t.ws}/notifications"):
        assert api.get(API + path, headers=t.writer.headers).status_code == 404, path
    assert api.patch(f"{API}/posts/{post}", json={"caption": "x"}, headers=t.writer.headers).status_code == 404
    assert t.ws not in [w["id"] for w in api.get(f"{API}/workspaces", headers=t.writer.headers).json()]
    # Their own workspace, their login and the post they wrote are untouched.
    assert api.get(f"{API}/workspaces/{t.writer.workspace_id}/members", headers=t.writer.headers).status_code == 200
    assert api.get(f"{API}/posts/{post}", headers=t.owner.headers).json()["created_by"] == t.writer.user_id
    assert t.writer.email not in members(api, t.owner)
    email, changes, staff = audit(db_exec, t.ws, "DELETE")[0]
    assert (email, staff) == (t.owner.email, None)
    assert changes == {"before": {"role": "member", "member_email": t.writer.email}}
    assert remove(api, t.owner, t.ws, t.writer).status_code == 404    # already gone


def test_only_the_owner_may(api):
    t = team(api)
    for actor in (t.priya, t.writer):
        assert set_role(api, actor, t.ws, t.writer, "admin").status_code == 403
        assert set_role(api, actor, t.ws, t.amit, "member").status_code == 403
        assert remove(api, actor, t.ws, t.amit).status_code == 403
        assert remove(api, actor, t.ws, t.owner).status_code == 403
    assert members(api, t.owner)[t.writer.email] == "member" and members(api, t.owner)[t.amit.email] == "admin"


def test_outsiders_learn_nothing_and_change_nothing(api):
    t, other = team(api), team(api)
    # The owner of another workspace: 404 for the workspace, as for one that doesn't exist.
    for ws in (t.ws, uuid.uuid4()):
        assert set_role(api, other.owner, ws, t.writer, "admin").json() == {"detail": "Workspace not found."}
        assert remove(api, other.owner, ws, t.writer).status_code == 404
    # In their own workspace they can't reach someone who isn't in it.
    assert remove(api, other.owner, other.ws, t.writer).status_code == 404
    assert set_role(api, other.owner, other.ws, t.writer, "admin").status_code == 404
    api.cookies.clear()
    assert api.patch(url(t.ws, t.writer), json={"role": "admin"}).status_code == 401
    assert api.delete(url(t.ws, t.writer)).status_code == 401
    assert members(api, t.owner)[t.writer.email] == "member"


def test_there_is_always_exactly_one_owner(api):
    t = team(api)
    assert set_role(api, t.owner, t.ws, t.owner, "member").status_code == 400
    assert remove(api, t.owner, t.ws, t.owner).status_code == 400
    assert set_role(api, t.owner, t.ws, t.priya, "owner").status_code == 400
    assert set_role(api, t.owner, t.ws, t.priya, "boss").status_code == 422
    roles = list(members(api, t.owner).values())
    assert roles.count("owner") == 1 and members(api, t.owner)[t.priya.email] == "admin"


def test_an_old_invitation_never_lets_a_removed_person_back(api):
    owner, late = register(api, "Priya Sharma"), register(api, "Rahul Verma")
    _, token = invited(api, owner, late.email)
    assert accept(api, token, late).status_code == 200
    assert remove(api, owner, owner.workspace_id, late).status_code == 200
    assert accept(api, token, late).status_code in (404, 409)
    assert late.email not in members(api, owner) and listing(api, owner)["items"] == []
    # Invited again on purpose, they can come back.
    assert accept(api, invited(api, owner, late.email)[1], late).status_code == 200


def test_a_link_from_a_removed_manager_no_longer_works(api):
    t = team(api)
    friend = register(api, "A Friend")
    assert invite(api, t.priya, friend.email, ws=t.ws).status_code == 202
    from .test_invitations import token_for

    token = token_for(friend.email)
    assert remove(api, t.owner, t.ws, t.priya).status_code == 200
    assert accept(api, token, friend).status_code in (403, 404, 409)
    assert friend.email not in members(api, t.owner)


def test_a_suspended_workspace_cannot_change_its_team(api, db_exec):
    t = team(api)
    db_exec("UPDATE workspaces SET status = 'suspended', suspended_at = now(), suspended_reason = 'test' WHERE id = :w", w=t.ws)
    assert set_role(api, t.owner, t.ws, t.writer, "admin").status_code == 403
    assert remove(api, t.owner, t.ws, t.writer).status_code == 403
    assert members(api, t.owner)[t.writer.email] == "member"


def test_removing_the_second_person_lets_a_one_person_business_go_on(api):
    owner, second = register(api, "Priya Sharma"), register(api, "Rahul Verma")
    assert accept(api, invited(api, owner, second.email)[1], second).status_code == 200
    brand = api.post(f"{API}/workspaces/{owner.workspace_id}/brands", json={"name": "Solo"}, headers=owner.headers).json()["id"]
    assert remove(api, owner, owner.workspace_id, second).status_code == 200
    post = draft(api, owner, brand)
    assert submit(api, owner, post).status_code == 200
    assert api.post(f"{API}/posts/{post}/approve", headers=owner.headers).status_code == 200


def test_a_removed_author_is_not_emailed_when_their_post_fails(api):
    from .conftest import run_job
    from .test_email import _send, _to
    from .test_publish_failed_notice import _approved
    from .test_publishing import make_account, publish_now

    t = team(api)
    post = _approved(api, t)
    account = make_account(api, t.owner, "facebook")
    jobs = publish_now(api, t.owner, post, [account["id"]])
    assert remove(api, t.owner, t.ws, t.writer).status_code == 200
    # Disconnected before it goes out, so it fails.
    assert api.delete(f"{API}/social/accounts/{account['id']}", headers=t.owner.headers).status_code == 200
    assert run_job(jobs[account["id"]])["status"] == "failed"
    _send()
    assert [m.kind for m in _to(t.priya.email)] == ["publish_failed"]    # the team still hears about it
    assert _to(t.writer.email) == []


def test_client_replies_do_not_go_to_someone_who_left(api, db_exec):
    from .test_approval_deadlines import _run_reminders, _set_round
    from .test_client_approvals import contact
    from .test_email import _send, _to

    t = team(api)
    cid = contact(api, t, email="neha@client.example")
    assert api.patch(f"{API}/workspaces/{t.ws}", json={"email_client_reminders": True}, headers=t.owner.headers).status_code == 200
    post = draft(api, t.writer, t.brand_id)
    assert submit(api, t.priya, post, assign_to_contact_id=cid).status_code == 200
    assert remove(api, t.owner, t.ws, t.priya).status_code == 200
    _set_round(db_exec, post, due_in_hours=4)
    _run_reminders()
    _send()
    assert _to("neha@client.example") == []      # their link stopped with the sender: nothing to remind them of
    assert _to(t.priya.email) == []
