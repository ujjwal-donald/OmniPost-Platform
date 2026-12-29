"""Home's one-request summary (GET /workspaces/{id}/home)."""
from .conftest import register
from .test_approval_deadlines import _set_round
from .test_client_approvals import API, draft, submit, team


def test_home_counts_lists_brand_filter_and_tenancy(api, db_exec):
    t = team(api)
    other_brand = api.post(f"{API}/workspaces/{t.ws}/brands", json={"name": "Other"}, headers=t.owner.headers).json()["id"]
    waiting = [draft(api, t.writer, t.brand_id) for _ in range(6)]
    for post_id in waiting:
        submit(api, t.writer, post_id)
    _set_round(db_exec, waiting[0], due_in_hours=-1)
    draft(api, t.writer, other_brand)

    body = api.get(f"{API}/workspaces/{t.ws}/home", headers=t.writer.headers).json()
    assert body["counts"] == {"pending_approval": 6, "draft": 1, "overdue": 1}
    assert len(body["pending_approval"]) == 5          # a preview; the count is exact
    assert body["failed"] == body["upcoming"] == body["recently_published"] == body["published_times"] == []
    assert {"id", "status", "approval_due_at", "media"} <= body["pending_approval"][0].keys()
    assert body["brands"] == {t.brand_id: {"scheduled": 0, "waiting": 6}, other_brand: {"scheduled": 0, "waiting": 0}}

    only = api.get(f"{API}/workspaces/{t.ws}/home", params={"brand_id": other_brand}, headers=t.writer.headers).json()
    assert only["counts"] == {"draft": 1, "overdue": 0} and list(only["brands"]) == [other_brand]

    stranger = register(api, "Someone Else")
    assert api.get(f"{API}/workspaces/{t.ws}/home", headers=stranger.headers).status_code == 404
    # Their own workspace with our brand id: nothing of ours comes back.
    theirs = api.get(f"{API}/workspaces/{stranger.workspace_id}/home", params={"brand_id": t.brand_id},
                     headers=stranger.headers).json()
    assert theirs["pending_approval"] == [] and theirs["brands"] == {} and theirs["counts"] == {"overdue": 0}


def test_home_cards_are_the_newest_and_the_soonest(api, db_exec):
    t = team(api)
    posts = [draft(api, t.writer, t.brand_id) for _ in range(12)]
    for n, post_id in enumerate(posts[:6]):      # published 0, 1, 2... days ago, touched in the opposite order
        db_exec("UPDATE posts SET status='published', content_hash='x', published_at=now() - make_interval(days => :n), "
                "updated_at=now() - make_interval(days => :m) WHERE id=:p", n=n * 4, m=30 - n, p=post_id)
    for n, post_id in enumerate(posts[6:]):      # planned in 1, 2... days, and one after the week
        db_exec("UPDATE posts SET status='scheduled', scheduled_at=now() + make_interval(days => :n) WHERE id=:p",
                n=n + 1 if n < 5 else 9, p=post_id)
    body = api.get(f"{API}/workspaces/{t.ws}/home", headers=t.writer.headers).json()
    assert [p["id"] for p in body["recently_published"]] == posts[:4]
    assert len(body["published_times"]) == 4                      # 0, 4, 8 and 12 days ago; not 16 and 20
    assert [p["id"] for p in body["upcoming"]] == posts[6:11] and body["upcoming_total"] == 5
    assert body["counts"]["scheduled"] == 6 and body["brands"][t.brand_id]["scheduled"] == 6


# ── GET /start: the frame of the app in one request ────────────────────
def test_start_is_the_same_as_the_separate_requests(api, db_exec):
    t = team(api)
    db_exec("INSERT INTO notifications (id, workspace_id, user_id, type, message) "
            "SELECT gen_random_uuid(), id, owner_id, 'manager_approved', 'Approved' FROM workspaces WHERE id = :w", w=t.ws)
    submit(api, t.writer, draft(api, t.writer, t.brand_id))
    body = api.get(f"{API}/start", params={"workspace_id": t.ws}, headers=t.owner.headers).json()

    def alone(path):
        return api.get(f"{API}{path}", headers=t.owner.headers).json()
    assert body["workspaces"] == alone("/workspaces")
    ws = body["open"]
    assert ws["id"] == t.ws and ws["pending_approval"] == 1
    assert ws["brands"] == alone(f"/workspaces/{t.ws}/brands") != []
    assert ws["members"] == alone(f"/workspaces/{t.ws}/members") != []
    assert ws["features"] == alone(f"/workspaces/{t.ws}/features")
    assert ws["accounts"] == alone(f"/social/workspaces/{t.ws}/accounts")
    assert ws["unread"] == alone(f"/workspaces/{t.ws}/notifications/unread-count")["unread"] == 1


def test_start_never_opens_somebody_elses_workspace(api, db_exec):
    t, stranger = team(api), register(api, "Someone Else")
    body = api.get(f"{API}/start", params={"workspace_id": t.ws}, headers=stranger.headers).json()
    assert body["open"]["id"] == stranger.workspace_id and t.ws not in str(body)
    assert api.get(f"{API}/start").status_code == 401
    db_exec("DELETE FROM workspace_members WHERE user_id = (SELECT owner_id FROM workspaces WHERE id = :w)", w=stranger.workspace_id)
    assert api.get(f"{API}/start", headers=stranger.headers).json() == {"workspaces": [], "open": None}


# ── The calendar and its "not on the calendar yet" list ────────────────
def test_calendar_sends_only_what_a_day_cell_shows(api, db_exec):
    t = team(api)
    planned, idea = draft(api, t.writer, t.brand_id), draft(api, t.writer, t.brand_id)
    db_exec("UPDATE posts SET status='scheduled', scheduled_at=now() + interval '1 day' WHERE id=:p", p=planned)
    [cell] = api.get(f"{API}/workspaces/{t.ws}/calendar", headers=t.writer.headers).json()
    assert cell["id"] == planned
    assert cell.keys() == {"id", "title", "status", "scheduled_at", "published_at", "brand_id"}
    rest = api.get(f"{API}/workspaces/{t.ws}/posts", params={"no_date": True}, headers=t.writer.headers).json()
    assert [p["id"] for p in rest["items"]] == [idea] and rest["total"] == 1
