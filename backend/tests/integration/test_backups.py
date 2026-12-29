"""Staff hear about it when database backups stop (deploy/backup writes backup_runs)."""
import pytest

from app.config import settings
from app.workers.tasks.monitoring import check_backups

from .conftest import make_staff, register

ADMIN = "/api/v1/admin"


@pytest.fixture()
def staff(api, db_exec, monkeypatch):
    monkeypatch.setattr(settings, "BACKUP_ALERT_HOURS", 30)
    db_exec("DELETE FROM backup_runs")
    db_exec("DELETE FROM admin_alerts WHERE alert_type = 'backup_missing'")
    yield make_staff(db_exec, register(api, "Bo Boss"))
    db_exec("DELETE FROM backup_runs")
    db_exec("DELETE FROM admin_alerts WHERE alert_type = 'backup_missing'")


def ran(db_exec, hours_ago, *, copied=True, error=None):
    db_exec("INSERT INTO backup_runs (started_at, finished_at, file_name, size_bytes, stored_offsite_at, error) "
            "SELECT t, t, CASE WHEN CAST(:e AS text) IS NULL THEN 'omnipost-x.dump.age' END, 1000, "
            "CASE WHEN :c THEN now() END, :e FROM (SELECT now() - make_interval(hours => :h) t) x",
            h=hours_ago, c=copied, e=error)


def alerts(api, staff, state="live"):
    r = api.get(f"{ADMIN}/alerts", params={"alert_type": "backup_missing", "state": state}, headers=staff.headers)
    assert r.status_code == 200, r.text
    return {a["details"]["what"]: a for a in r.json()["items"]}


def shown(api, staff):
    return api.get(f"{ADMIN}/overview", headers=staff.headers).json()["backups"]


def test_no_backup_raises_one_alert_that_closes_itself(api, db_exec, staff):
    assert shown(api, staff) == {"last_at": None, "last_offsite_at": None, "size_bytes": None, "late": True}
    assert check_backups()["late"] == ["backup", "copy"]
    check_backups()                                            # an hour later: the same alerts, not new ones
    live = alerts(api, staff)
    assert set(live) == {"backup", "copy"} and live["backup"]["severity"] == "critical"
    assert live["backup"]["details"]["last"] is None

    ran(db_exec, 1)
    assert check_backups()["late"] == [] and alerts(api, staff) == {}
    assert "automatically" in alerts(api, staff, "resolved")["backup"]["resolution_note"]
    now = shown(api, staff)
    assert now["late"] is False and now["size_bytes"] == 1000 and now["last_at"] == now["last_offsite_at"]


def test_a_backup_without_a_copy_in_the_second_place_is_not_enough(api, db_exec, staff):
    ran(db_exec, 40)
    ran(db_exec, 1, copied=False)
    ran(db_exec, 0, copied=False, error="copy to the second place failed: no route")
    assert check_backups()["late"] == ["copy"]
    alert = alerts(api, staff)["copy"]
    assert alert["details"]["last"] and "no route" in alert["details"]["problem"]
    assert shown(api, staff)["late"] is True


def test_failed_runs_and_old_backups_do_not_count(db_exec, staff):
    ran(db_exec, 31)
    ran(db_exec, 0, copied=False, error="backup failed: disk full")
    assert check_backups()["late"] == ["backup", "copy"]


def test_a_computer_that_makes_no_backups_is_not_checked(api, db_exec, staff, monkeypatch):
    monkeypatch.setattr(settings, "BACKUP_ALERT_HOURS", 0)
    assert check_backups() == {"checked": False}
    assert alerts(api, staff) == {} and shown(api, staff) is None


# ── Going back to a backup (the SQL of make_safe in deploy/backup/omnipost-backup.sh) ──
def test_a_restore_never_posts_twice_and_signs_everybody_out(api, db_exec):
    from pathlib import Path

    from app.workers.tasks.cleanup import cleanup_stale_jobs
    from app.workers.tasks.publish import dispatch_due_jobs

    from .test_client_approvals import draft, status_of, submit, team
    from .test_publishing import make_account

    script = (Path(__file__).parents[3] / "deploy/backup/omnipost-backup.sh").read_text(encoding="utf-8")
    sql = script.split("make_safe() {")[1].split("<<'SQL'\n")[1].split("\nSQL\n")[0]

    t = team(api)
    account = make_account(api, t.owner, "facebook")["id"]

    def planned(due):
        post = draft(api, t.writer, t.brand_id)
        assert submit(api, t.writer, post).status_code == 200
        assert api.post(f"/api/v1/posts/{post}/approve", headers=t.priya.headers).status_code == 200
        db_exec("UPDATE posts SET status='scheduled', scheduled_at = now() + CAST(:d AS interval) WHERE id = :p", d=due, p=post)
        db_exec("INSERT INTO publish_jobs (id, post_id, social_account_id, status, attempt_number, scheduled_for) "
                "VALUES (gen_random_uuid(), :p, :a, 'queued', 0, now() + CAST(:d AS interval))", p=post, a=account, d=due)
        return post
    went_out, tomorrow = planned("-3 hours"), planned("1 day")

    for statement in sql.split(";\n"):
        if statement.strip(" ;\n"):
            db_exec(statement)
    dispatch_due_jobs.apply().get()
    cleanup_stale_jobs.apply().get()

    def job(post):
        return db_exec("SELECT status::text, result FROM publish_jobs WHERE post_id = :p", p=post).one()
    assert job(went_out) == ("needs_review", None) and status_of(api, t.owner, went_out) == "failed"
    assert job(tomorrow)[0] == "queued" and status_of(api, t.owner, tomorrow) == "scheduled"
    assert db_exec("SELECT count(*) FROM refresh_tokens WHERE NOT is_revoked").scalar() == 0
