"""The nightly usage count (workers/tasks/usage.py) and the staff Alerts API
(/api/v1/admin/alerts) against the real database."""
from datetime import datetime, timedelta, timezone

import pytest

from .conftest import register, run_job
from .test_admin_api import ADMIN, admin, audit_rows  # noqa: F401 (fixture)
from .test_client_approvals import _set_setting
from .test_plan_features import new_brand, new_post, set_plan
from .test_publishing import approved_post, make_account, publish_now

pytestmark = pytest.mark.integration

WHY = {"reason": "integration test"}
DEFAULTS = {"usage_spike_factor": 5, "usage_spike_min_posts": 50,
            "failure_alert_percent": 50, "failure_alert_min_jobs": 5}


@pytest.fixture(autouse=True)
def default_thresholds(database, db_exec):
    yield
    for key, value in DEFAULTS.items():
        _set_setting(db_exec, key, value)


def count_today() -> dict:
    from app.workers.tasks.usage import count_usage

    return count_usage(datetime.now(timezone.utc).date())


def usage(db_exec, actor) -> dict:
    rows = db_exec("SELECT metric, actual_value, logged_value FROM usage_daily WHERE workspace_id = :ws",
                   ws=actor.workspace_id).all()
    return {metric: (actual, logged) for metric, actual, logged in rows}


def alerts(db_exec, actor, live_only=True) -> list:
    sql = ("SELECT alert_type, status, details, dedupe_key, last_seen_at FROM admin_alerts "
           "WHERE workspace_id = :ws" + (" AND status <> 'resolved'" if live_only else "") + " ORDER BY first_seen_at")
    return db_exec(sql, ws=actor.workspace_id).all()


def of_type(rows, alert_type) -> list:
    return [r for r in rows if r.alert_type == alert_type]


def test_counts_match_the_tables_and_the_usage_log(api, db_exec):
    customer = register(api)
    account = make_account(api, customer)
    post_id = approved_post(api, customer)
    new_post(api, customer, new_brand(api, customer).json()["id"])
    job_id = publish_now(api, customer, post_id, [account["id"]])[account["id"]]
    assert run_job(job_id)["status"] == "published"

    count_today()
    counts = usage(db_exec, customer)
    assert counts["posts_created"] == (2, 2)
    assert counts["posts_published"] == (1, 1)
    assert counts["posts_published_facebook"] == (1, None)
    assert counts["publish_jobs_finished"] == (1, None)
    assert "publish_jobs_failed" not in counts                       # zero rows are not written
    assert (counts["brands"], counts["members"], counts["social_accounts"]) == ((2, None), (1, None), (1, None))
    assert alerts(db_exec, customer) == []

    # Running the same day again replaces its rows instead of adding to them.
    count_today()
    assert usage(db_exec, customer) == counts


def test_mismatch_and_over_limit_raise_one_alert_each_and_refresh_it(api, db_exec):
    customer = register(api)
    brand_id = new_brand(api, customer).json()["id"]
    new_brand(api, customer, "Second")
    new_post(api, customer, brand_id)
    # A code path that created a post without logging it.
    db_exec("DELETE FROM usage_logs WHERE workspace_id = :ws", ws=customer.workspace_id)
    set_plan(db_exec, customer, "free")                              # allows 1 brand; it has 2

    count_today()
    live = alerts(db_exec, customer)
    mismatch = of_type(live, "usage_mismatch")
    assert len(mismatch) == 1
    assert mismatch[0].details["metric"] == "posts_created"
    assert (mismatch[0].details["actual"], mismatch[0].details["logged"]) == (1, 0)
    over = of_type(live, "over_limit")
    assert [o.details["metric"] for o in over] == ["max_brands"]
    assert (over[0].details["limit"], over[0].details["actual"]) == (1, 2)

    count_today()
    again = alerts(db_exec, customer)
    assert len(again) == len(live)                                   # refreshed, not duplicated
    assert of_type(again, "over_limit")[0].last_seen_at >= over[0].last_seen_at


def test_spike_and_failure_rate(api, db_exec):
    _set_setting(db_exec, "usage_spike_min_posts", 5)
    _set_setting(db_exec, "failure_alert_min_jobs", 2)
    customer = register(api)
    brand_id = new_brand(api, customer).json()["id"]
    for _ in range(5):
        new_post(api, customer, brand_id)
    account = make_account(api, customer)
    jobs = [publish_now(api, customer, approved_post(api, customer, f"post {i}"), [account["id"]])[account["id"]]
            for i in range(2)]
    db_exec("UPDATE publish_jobs SET status = 'failed', processed_at = now() WHERE id = ANY(CAST(:ids AS uuid[]))",
            ids=jobs)

    count_today()
    live = alerts(db_exec, customer)
    spike = of_type(live, "usage_spike")
    assert len(spike) == 1 and spike[0].details["actual"] == 7 and spike[0].details["daily_average_before"] == 0
    failing = of_type(live, "high_failure_rate")
    assert len(failing) == 1 and (failing[0].details["failed"], failing[0].details["percent"]) == (2, 100)


def test_a_quiet_workspace_raises_nothing(api, db_exec):
    customer = register(api)
    new_post(api, customer, new_brand(api, customer).json()["id"])
    count_today()
    assert alerts(db_exec, customer) == []


def test_an_older_day_is_recounted_without_snapshots_or_limit_checks(api, db_exec):
    from app.workers.tasks.usage import count_usage

    customer = register(api)
    new_post(api, customer, new_brand(api, customer).json()["id"])
    long_ago = datetime.now(timezone.utc).date() - timedelta(days=30)
    db_exec("UPDATE posts SET created_at = :t WHERE brand_id IN (SELECT id FROM brands WHERE workspace_id = :ws)",
            t=datetime.combine(long_ago, datetime.min.time(), tzinfo=timezone.utc) + timedelta(hours=3),
            ws=customer.workspace_id)
    count_usage(long_ago)
    rows = db_exec("SELECT metric FROM usage_daily WHERE workspace_id = :ws AND day = :d",
                   ws=customer.workspace_id, d=long_ago).scalars().all()
    assert "posts_created" in rows and "brands" not in rows


# ── Staff Alerts API ───────────────────────────────────────────────────
def over_limit_alert(api, db_exec, admin) -> tuple:  # noqa: F811
    customer = register(api)
    new_brand(api, customer)
    new_brand(api, customer, "Second")
    set_plan(db_exec, customer, "free")
    count_today()
    items = api.get(f"{ADMIN}/alerts", params={"workspace_id": customer.workspace_id},
                    headers=admin.headers).json()["items"]
    assert [i["alert_type"] for i in items] == ["over_limit"]
    return customer, items[0]


def test_alerts_do_not_exist_for_customers(api):
    customer = register(api)
    assert api.get(f"{ADMIN}/alerts", headers=customer.headers).status_code == 404
    assert api.patch(f"{ADMIN}/alerts/00000000-0000-0000-0000-000000000000", headers=customer.headers,
                     json={"status": "resolved", **WHY}).status_code == 404


def test_staff_acknowledge_then_resolve_and_each_step_is_audited(api, db_exec, admin):  # noqa: F811
    customer, alert = over_limit_alert(api, db_exec, admin)
    assert alert["status"] == "open" and alert["workspace_name"] and alert["details"]["metric"] == "max_brands"
    url = f"{ADMIN}/alerts/{alert['id']}"

    assert api.patch(url, json={"status": "acknowledged"}, headers=admin.headers).status_code == 422   # no reason
    r = api.patch(url, json={"status": "acknowledged", **WHY}, headers=admin.headers)
    assert r.status_code == 200 and r.json()["status"] == "acknowledged"
    assert api.patch(url, json={"status": "acknowledged", **WHY}, headers=admin.headers).status_code == 409
    # Still live: the overview counts it, and the nightly check keeps refreshing it.
    assert alert["id"] in [i["id"] for i in api.get(f"{ADMIN}/alerts", headers=admin.headers,
                                                    params={"limit": 200}).json()["items"]]

    r = api.patch(url, json={"status": "resolved", "reason": "Customer moved back to Founding"}, headers=admin.headers)
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "resolved" and body["resolved_at"] and body["resolution_note"] == "Customer moved back to Founding"
    assert api.patch(url, json={"status": "acknowledged", **WHY}, headers=admin.headers).status_code == 409

    resolved = api.get(f"{ADMIN}/alerts", params={"state": "resolved", "workspace_id": customer.workspace_id},
                       headers=admin.headers).json()
    assert [i["id"] for i in resolved["items"]] == [alert["id"]]
    trail = audit_rows(api, admin, entity_id=alert["id"])
    assert [t["action"] for t in trail] == ["ALERT_UPDATE", "ALERT_UPDATE"]
    assert trail[0]["reason"] == "Customer moved back to Founding" and trail[0]["workspace_id"] is None


def test_a_resolved_alert_comes_back_only_while_the_cause_is_there(api, db_exec, admin):  # noqa: F811
    customer, alert = over_limit_alert(api, db_exec, admin)
    api.patch(f"{ADMIN}/alerts/{alert['id']}", json={"status": "resolved", **WHY}, headers=admin.headers)

    count_today()                                                    # still 2 brands on a 1-brand plan
    live = api.get(f"{ADMIN}/alerts", params={"workspace_id": customer.workspace_id}, headers=admin.headers).json()
    assert live["total"] == 1 and live["items"][0]["id"] != alert["id"]
    api.patch(f"{ADMIN}/alerts/{live['items'][0]['id']}", json={"status": "resolved", **WHY}, headers=admin.headers)

    set_plan(db_exec, customer, "founding")                          # cause gone
    count_today()
    live = api.get(f"{ADMIN}/alerts", params={"workspace_id": customer.workspace_id}, headers=admin.headers).json()
    assert live["total"] == 0


def test_unknown_alert_is_404(api, admin):  # noqa: F811
    r = api.patch(f"{ADMIN}/alerts/00000000-0000-0000-0000-000000000000", json={"status": "resolved", **WHY},
                  headers=admin.headers)
    assert r.status_code == 404
