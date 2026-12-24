"""Send a post's waiting publish jobs, make it `hours` old, and collect its
numbers once: what the worker and Beat do, on the browser-test database.
Every account there is a test account, so nothing is really posted or read.

    python frontend/e2e/run_metrics.py <post_id> <hours>
"""
import sys

import e2e_env

e2e_env.configure()

from sqlalchemy import text  # noqa: E402

from app.db.session import worker_session  # noqa: E402
from app.workers.tasks.metrics import collect_post_metrics  # noqa: E402
from app.workers.tasks.publish import publish_post_task  # noqa: E402

post_id, hours = sys.argv[1], float(sys.argv[2])
with worker_session() as db:
    jobs = [str(r) for r in db.execute(text("SELECT id FROM publish_jobs WHERE post_id = :p AND status = 'queued'"), {"p": post_id}).scalars()]
for job_id in jobs:
    print(publish_post_task.apply(kwargs={"job_id": job_id}).get())
with worker_session() as db:
    db.execute(text("UPDATE publish_jobs SET processed_at = now() - make_interval(secs => :s) WHERE post_id = :p"), {"s": hours * 3600, "p": post_id})
    db.commit()
print(collect_post_metrics.apply().get())
