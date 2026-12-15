"""Run the nightly usage check once, now, on the browser-test database.

The browser tests have no Celery beat; this runs the same code the 00:30 UTC
job runs (app/workers/tasks/usage.py) for today, so alerts appear at once.
Test database only.

    python frontend/e2e/run_usage_check.py
"""
import e2e_env

e2e_env.configure()

from datetime import datetime, timezone  # noqa: E402

from app.workers.tasks.usage import count_usage  # noqa: E402

print(count_usage(datetime.now(timezone.utc).date()))
