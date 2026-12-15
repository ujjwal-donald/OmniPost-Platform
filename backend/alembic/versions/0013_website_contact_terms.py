"""Public website: contact form messages and sign-up consent.

- contact_requests        messages from the website's contact / early-access form
- users                   terms_accepted_at, terms_version: when the person agreed to
                          the Terms and Privacy Policy at sign-up, and which version
- omnipost_admin          may read contact requests and mark them handled

Revision ID: 0013_website_contact_terms
Revises: 0012_member_invitations
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0013_website_contact_terms"
down_revision = "0012_member_invitations"
branch_labels = None
depends_on = None

ROLE = "omnipost_admin"
_UUID = postgresql.UUID(as_uuid=True)
_NOW = sa.text("now()")


def upgrade() -> None:
    op.create_table(
        "contact_requests",
        sa.Column("id", _UUID, primary_key=True),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("email", sa.String(254), nullable=False),
        sa.Column("company", sa.String(160), nullable=True),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("ip_address", sa.String(45), nullable=True),
        sa.Column("handled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=_NOW),
        sa.CheckConstraint("kind IN ('contact', 'early_access')", name="ck_contact_request_kind"),
        sa.CheckConstraint("email = lower(email)", name="ck_contact_request_email_lower"),
    )
    op.create_index("ix_contact_requests_created", "contact_requests", ["created_at"])
    op.add_column("users", sa.Column("terms_accepted_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("users", sa.Column("terms_version", sa.String(20), nullable=True))

    op.execute(f"GRANT SELECT ON contact_requests TO {ROLE}")
    op.execute(f"GRANT UPDATE (handled_at) ON contact_requests TO {ROLE}")
    op.execute(f"GRANT SELECT (terms_accepted_at, terms_version) ON users TO {ROLE}")


def downgrade() -> None:
    op.execute(f"REVOKE SELECT (terms_accepted_at, terms_version) ON users FROM {ROLE}")
    op.execute(f"REVOKE ALL PRIVILEGES ON contact_requests FROM {ROLE}")
    op.drop_column("users", "terms_version")
    op.drop_column("users", "terms_accepted_at")
    op.drop_index("ix_contact_requests_created", table_name="contact_requests")
    op.drop_table("contact_requests")
