"""Print a one-time backup code for a staff login of the browser tests.

    python staff_code.py e2e-staff@example.com
    python staff_code.py someone@example.com --promote   (make them staff, no phone yet; prints nothing)

A backup code, because a phone code works once per 30 seconds and the tests
sign in more often than that. The e2e database only.
"""
import secrets
import sys

import e2e_env

sync_url = e2e_env.configure()

from sqlalchemy import create_engine, text  # noqa: E402

from app.services.encryption import encrypt_token  # noqa: E402
from app.services.second_step import hash_backup_code, new_secret  # noqa: E402

email = sys.argv[1]
engine = create_engine(sync_url)
with engine.begin() as conn:
    if "--promote" in sys.argv:
        assert conn.execute(text("UPDATE users SET platform_role = 'super_admin' WHERE email = :e"), {"e": email}).rowcount == 1
    else:
        code = f"e2e{secrets.token_hex(4)}"
        done = conn.execute(text(
            "INSERT INTO staff_second_steps (user_id, secret_encrypted, enabled_at, backup_code_hashes) "
            "SELECT id, :s, now(), jsonb_build_array(CAST(:h AS text)) FROM users WHERE email = :e AND platform_role IS NOT NULL "
            "ON CONFLICT (user_id) DO UPDATE SET backup_code_hashes = staff_second_steps.backup_code_hashes || EXCLUDED.backup_code_hashes"
        ), {"s": encrypt_token(new_secret()), "h": hash_backup_code(code), "e": email})
        assert done.rowcount == 1, f"{email} is not a staff login"
        print(code, end="")
engine.dispose()
