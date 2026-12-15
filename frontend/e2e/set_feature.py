"""Switch one plan feature on or off for one workspace (browser-test database).

Writes the same per-workspace override the staff console does, without the
console, so a test can see how the app looks on a smaller plan. Test database
only.

    python frontend/e2e/set_feature.py <workspace_id> <feature_key> on|off|plan
    python frontend/e2e/set_feature.py --global <feature_key> on|off      (the kill switch)
"""
import sys

import e2e_env

e2e_env.configure()

from sqlalchemy import create_engine, text  # noqa: E402

workspace_id, key, state = sys.argv[1], sys.argv[2], sys.argv[3]
engine = create_engine(e2e_env.os.environ["SYNC_DATABASE_URL"])
with engine.begin() as conn:
    if workspace_id == "--global":
        conn.execute(text("UPDATE features SET global_enabled = :on WHERE key = :k"), {"k": key, "on": state == "on"})
    elif state == "plan":
        conn.execute(text("DELETE FROM workspace_feature_overrides WHERE workspace_id = :ws AND feature_key = :k"),
                     {"ws": workspace_id, "k": key})
    else:
        conn.execute(text(
            "INSERT INTO workspace_feature_overrides (id, workspace_id, feature_key, enabled, reason, set_by_user_id) "
            "SELECT gen_random_uuid(), :ws, :k, :on, 'browser test', owner_id FROM workspaces WHERE id = :ws "
            "ON CONFLICT (workspace_id, feature_key) DO UPDATE SET enabled = :on"
        ), {"ws": workspace_id, "k": key, "on": state == "on"})
engine.dispose()
