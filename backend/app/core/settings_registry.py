"""Platform settings registry — settings the super admin changes from the
admin panel that are not per-plan features.

This file DEFINES each setting (key, type, default, allowed range); the
`platform_settings` table stores its current VALUE. Code reads a setting
with app.services.platform_settings.get_setting, never from .env or a
constant, so a change in the admin panel applies on the next request.

Adding a setting: add a SettingDef below and read it where it applies. The
row is created at startup. Never rename a key.
See docs/omnipost-docs/08_admin_panel_database.md §5.
"""
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class SettingDef:
    key: str
    value_type: str          # boolean | integer | string
    default: Any
    description: str
    minimum: int | None = None   # integer settings only
    maximum: int | None = None

    def validate(self, value: Any) -> Any:
        """Return the value if it is valid for this setting, else raise ValueError."""
        if self.value_type == "boolean":
            if not isinstance(value, bool):
                raise ValueError("must be true or false")
        elif self.value_type == "integer":
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError("must be a whole number")
            if self.minimum is not None and value < self.minimum:
                raise ValueError(f"must be at least {self.minimum}")
            if self.maximum is not None and value > self.maximum:
                raise ValueError(f"must be at most {self.maximum}")
        elif self.value_type == "string":
            if not isinstance(value, str):
                raise ValueError("must be text")
        return value


SETTINGS: tuple[SettingDef, ...] = (
    SettingDef(
        "setup_link_hours", "integer", 48,
        "How long a 'set your password' link stays valid, in hours.",
        minimum=1, maximum=720,
    ),
    # ── Client approval links (0007) ──────────────────────────────────
    # The three expiry values are read together through
    # app.services.approval_links.expiry_bounds, which keeps
    # min <= default <= max even if they were saved out of order.
    SettingDef(
        "approval_link_min_expiry_minutes", "integer", 15,
        "Shortest lifetime a client approval link may have, in minutes.",
        minimum=5, maximum=1440,
    ),
    SettingDef(
        "approval_link_max_expiry_minutes", "integer", 43200,
        "Longest lifetime a client approval link may have, in minutes (43200 = 30 days).",
        minimum=60, maximum=86400,
    ),
    SettingDef(
        "approval_link_default_minutes", "integer", 10080,
        "Lifetime of a client approval link when the workspace has not set its own default, "
        "in minutes (10080 = 7 days).",
        minimum=5, maximum=86400,
    ),
    SettingDef(
        "public_approval_requests_per_minute_per_ip", "integer", 30,
        "How many requests one IP address may make to client approval pages per minute.",
        minimum=5, maximum=300,
    ),
    SettingDef(
        "public_approval_decides_per_hour_per_link", "integer", 10,
        "How many approve / request-changes attempts one client link accepts per hour.",
        minimum=1, maximum=100,
    ),
    SettingDef(
        "link_guessing_alert_threshold", "integer", 50,
        "Invalid client-link tokens from one IP in an hour that raise a 'link guessing' alert.",
        minimum=10, maximum=1000,
    ),
    SettingDef(
        "link_volume_alert_threshold", "integer", 200,
        "Client links created by one workspace in a day that raise a 'link volume spike' alert.",
        minimum=10, maximum=10000,
    ),
    # ── Approval deadlines (0009) ─────────────────────────────────────
    # Read together through app.services.approval_deadlines.due_bounds,
    # which keeps min <= default <= max whatever order they were saved in.
    SettingDef(
        "approval_due_min_hours", "integer", 1,
        "Shortest approval deadline a post may be given, in hours.",
        minimum=1, maximum=168,
    ),
    SettingDef(
        "approval_due_max_hours", "integer", 336,
        "Longest approval deadline a post may be given, in hours (336 = 14 days).",
        minimum=24, maximum=2160,
    ),
    SettingDef(
        "approval_due_default_hours", "integer", 48,
        "Approval deadline when neither the brand nor the workspace has set one, in hours.",
        minimum=1, maximum=2160,
    ),
    SettingDef(
        "max_emails_per_workspace_per_day", "integer", 200,
        "The most emails one workspace may send in 24 hours (reminders and notifications). "
        "Emails over the cap are skipped; in-app notifications still arrive.",
        minimum=10, maximum=10000,
    ),
    SettingDef(
        "approval_escalate_default_hours", "integer", 24,
        "How long after the deadline an unanswered post is escalated to all managers, "
        "when the brand has not set its own delay, in hours.",
        minimum=1, maximum=720,
    ),
    # Team invitations (0012)
    SettingDef(
        "invitation_expiry_hours", "integer", 168,
        "How long an emailed team invitation works, in hours (168 = 7 days).",
        minimum=24, maximum=720,
    ),
    SettingDef(
        "max_invitations_per_workspace_per_day", "integer", 20,
        "The most team invitations one workspace may email in 24 hours.",
        minimum=1, maximum=500,
    ),
    SettingDef(
        "max_invitations_per_address_per_day", "integer", 5,
        "The most team invitations one address may receive in 24 hours, from all workspaces together.",
        minimum=1, maximum=50,
    ),
    SettingDef(
        "invitation_requests_per_minute_per_ip", "integer", 60,
        "How many requests one IP address may make to team invitation pages per minute. "
        "A whole office can share one address.",
        minimum=10, maximum=1000,
    ),
    SettingDef(
        "allow_direct_member_add", "boolean", True,
        "Let owners add an existing login to their team at once, without an invitation. Switch this off "
        "when invitation emails work: an invitation also proves the address and asks the person first.",
    ),
    # Website contact form (0013)
    SettingDef(
        "contact_requests_per_hour_per_ip", "integer", 5,
        "How many messages one IP address may send through the website's contact form per hour.",
        minimum=1, maximum=100,
    ),
    SettingDef(
        "contact_inbox_email", "string", "",
        "Where messages from the website's contact form are emailed. Empty: they are only stored.",
    ),
    # AI captions (services/ai)
    SettingDef(
        "ai_model", "string", "claude-sonnet-5-5",
        "The AI model that writes captions, for example claude-sonnet-5-5, claude-opus-5-5 or claude-haiku-5-5. "
        "Takes effect on the next request; cheaper models cost less per caption.",
    ),
    SettingDef(
        "ai_requests_per_minute_per_user", "integer", 6,
        "How many AI writing requests one person may make per minute, on top of their workspace's monthly allowance.",
        minimum=1, maximum=60,
    ),
    # Nightly usage check (workers/tasks/usage.py)
    SettingDef(
        "usage_spike_factor", "integer", 5,
        "Raise a usage-spike alert when a workspace creates this many times its usual daily number of posts.",
        minimum=2, maximum=100,
    ),
    SettingDef(
        "usage_spike_min_posts", "integer", 50,
        "A usage-spike alert needs at least this many posts created in one day, so small teams are not flagged.",
        minimum=5, maximum=100000,
    ),
    SettingDef(
        "failure_alert_percent", "integer", 50,
        "Raise a failure alert when at least this percent of a workspace's publishing jobs on a day failed.",
        minimum=10, maximum=100,
    ),
    SettingDef(
        "failure_alert_min_jobs", "integer", 5,
        "A failure alert needs at least this many finished publishing jobs that day, so one failed post "
        "out of two is not an alert.",
        minimum=1, maximum=10000,
    ),
)

SETTINGS_BY_KEY: dict[str, SettingDef] = {s.key: s for s in SETTINGS}
