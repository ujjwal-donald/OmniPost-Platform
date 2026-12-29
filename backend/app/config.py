"""Application settings — fail-fast at boot.

Secrets have no defaults: the app refuses to start with a clear error
instead of failing at 9am when the first scheduled post fires.
"""
from functools import lru_cache
from typing import List

from cryptography.fernet import Fernet
from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_PLACEHOLDER_SECRETS = {
    "CHANGE_ME",
    "your-secret-key",
    "your-fernet-key",
}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", case_sensitive=False, extra="ignore")

    # --- App ---
    APP_NAME: str = "AI Content Creator API"
    APP_VERSION: str = "0.1.0"
    ENVIRONMENT: str = "development"  # development | staging | production | test
    DEBUG: bool = False

    # --- Database (PostgreSQL 16) ---
    DATABASE_URL: str  # postgresql+asyncpg://user:pass@host:5432/db
    SYNC_DATABASE_URL: str = ""  # derived from DATABASE_URL when empty
    # The admin API's own database login (a member of the `omnipost_admin`
    # role, see migration 0006). Empty = connect as DATABASE_URL's user and
    # switch to that role, which needs that user to be a member of it.
    ADMIN_DATABASE_URL: str = ""
    # Connection pools are PER PROCESS. Budget against Postgres
    # max_connections (default 100): each API process uses up to
    # POOL_SIZE + MAX_OVERFLOW (+5 admin); each worker process up to the same.
    # Default 5 + 10: 3 API processes + 2 worker processes + beat ≈ 100 worst case.
    DB_POOL_SIZE: int = 5
    DB_MAX_OVERFLOW: int = 10
    # A runaway query or a forgotten open transaction must not hold locks
    # (a post's row lock blocks its "Post now") or connections forever.
    DB_STATEMENT_TIMEOUT_MS: int = 30_000
    DB_IDLE_IN_TRANSACTION_TIMEOUT_MS: int = 300_000  # API only; uploads can be slow
    POST_LOCK_WAIT_MS: int = 5_000  # how long a change waits for another change on the same post
    WORKER_STATEMENT_TIMEOUT_MS: int = 60_000

    # --- Redis (Celery broker + rate limiting) ---
    REDIS_URL: str = "redis://127.0.0.1:6379/0"   # not "localhost": Windows tries IPv6 first and waits 2 s

    # --- Auth / JWT (PyJWT; python-jose is NOT used: CVE-2024-33663/64) ---
    SECRET_KEY: str
    JWT_ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 30
    REFRESH_TOKEN_EXPIRE_DAYS: int = 14
    JWT_ISSUER: str = "ai-content-creator-api"
    JWT_AUDIENCE: str = "ai-content-creator-client"

    # --- Cookies (refresh token travels ONLY in an HttpOnly cookie) ---
    COOKIE_SECURE: bool = False  # MUST be true in staging/production (HTTPS)
    REFRESH_COOKIE_NAME: str = "refresh_token"
    REFRESH_COOKIE_PATH: str = "/api/v1/auth"
    CSRF_COOKIE_NAME: str = "csrf_token"
    CSRF_HEADER_NAME: str = "X-CSRF-Token"

    # --- OAuth token encryption at rest (Fernet: AES-128-CBC + HMAC-SHA256) ---
    # Generate: python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
    FERNET_KEY: str

    # --- CORS: exact origins only, never "*" with credentials ---
    ALLOWED_ORIGINS: List[str] = ["http://localhost:5173", "http://localhost:3000"]

    # --- Reverse proxy ---
    # Only honour X-Forwarded-For when a proxy you control overwrites it
    # (nginx, Caddy, an ALB). Off = the TCP peer address is used, which cannot
    # be spoofed. TRUSTED_PROXY_COUNT = how many proxies sit in front.
    TRUST_X_FORWARDED_FOR: bool = False
    TRUSTED_PROXY_COUNT: int = 1

    # --- Rate limiting ---
    RATE_LIMIT_AUTH_ATTEMPTS: int = 5
    RATE_LIMIT_AUTH_WINDOW_SECONDS: int = 900  # 15 minutes per IP
    RATE_LIMIT_WORKSPACE_PER_MINUTE: int = 120

    # --- Meta (Facebook / Instagram) ---
    META_APP_ID: str = ""
    META_APP_SECRET: str = ""
    # Meta retires each version about two years after release (v21.0 on
    # 2027-01-21). v26.0 was the latest on 2026-12-02; the v22-v26 changelogs
    # change none of the login, Pages or Instagram publishing calls we make.
    META_GRAPH_API_VERSION: str = "v26.0"  # config, never hardcoded in adapters
    # Performance numbers (services/insights.py). Switch on only after Meta has
    # approved read_insights and instagram_manage_insights: it adds them to the
    # Facebook login, which can fail while they are not approved.
    META_INSIGHTS_ENABLED: bool = False
    META_REDIRECT_URI: str = "http://localhost:8000/api/v1/social/callback/facebook"

    # --- LinkedIn ---
    LINKEDIN_CLIENT_ID: str = ""
    LINKEDIN_CLIENT_SECRET: str = ""
    LINKEDIN_REDIRECT_URI: str = "http://localhost:8000/api/v1/social/callback/linkedin"
    # Sent as the LinkedIn-Version header (YYYYMM). LinkedIn retires each
    # version about a year after release, so move this forward regularly.
    # 202611 was the latest listed on LinkedIn's versioning page on 2026-12-22.
    LINKEDIN_API_VERSION: str = "202611"

    # --- X (Twitter) ---
    X_CLIENT_ID: str = ""
    X_CLIENT_SECRET: str = ""
    # X wants 127.0.0.1, not localhost, on a development machine.
    X_REDIRECT_URI: str = "http://127.0.0.1:8000/api/v1/social/callback/x"

    # --- Frontend (OAuth callback redirects back here) ---
    FRONTEND_URL: str = "http://localhost:5173"
    # --- Public website (marketing pages, legal pages). Empty = FRONTEND_URL.
    # Meta's data-deletion status page lives there (/data-deletion).
    WEBSITE_URL: str = ""
    # Date of the Terms/Privacy text people agree to at sign-up; stored on the
    # user. Change it when the legal pages change materially.
    TERMS_VERSION: str = "2026-12-09"

    # --- AI captions (docs/post_types_reports_ai_plan.md §4) ---
    # The provider key is a secret: environment only, never the database.
    # Empty = AI writing is unavailable on this server, whatever plans say.
    # The model and limits are platform settings, changeable without a deploy.
    ANTHROPIC_API_KEY: str = ""
    AI_REQUEST_TIMEOUT_SECONDS: float = 60.0
    # Development and browser tests only: a practice writer that returns
    # obvious placeholder text, with no key, no network and no cost.
    # Refused in production, like mock social accounts.
    AI_PRACTICE_MODE: bool = False

    # --- Error reporting (Sentry). Empty DSN = off. ---
    SENTRY_DSN: str = ""
    SENTRY_ENVIRONMENT: str = ""  # empty = ENVIRONMENT
    SENTRY_TRACES_SAMPLE_RATE: float = 0.0  # performance tracing; errors are always sent

    # Staff get an alert when the newest backup, or its copy in the second place,
    # is older than this. 0 = not checked (only the production stack makes backups).
    BACKUP_ALERT_HOURS: int = 0

    # --- Outgoing email (docs/approval_reminders_certificate_plan.md §10) ---
    # "console" writes each email to the log (development); "smtp" sends it
    # through any provider's SMTP relay (SES, Resend, Brevo, Postmark…);
    # "off" sends nothing and the app says so where email would be offered.
    # "memory" keeps them in a list for the tests.
    EMAIL_BACKEND: str = "console"   # console | smtp | off | memory
    EMAIL_FROM_ADDRESS: str = ""     # e.g. notifications@yourdomain.in (required for smtp)
    SMTP_HOST: str = ""
    SMTP_PORT: int = 587
    SMTP_USERNAME: str = ""
    SMTP_PASSWORD: str = ""
    SMTP_STARTTLS: bool = True       # port 587; set false and SMTP_SSL true for 465
    SMTP_SSL: bool = False
    SMTP_TIMEOUT_SECONDS: int = 15
    # The name customers and their clients see in emails. One place, because
    # the product is being renamed.
    PRODUCT_NAME: str = "OmniPost"

    # --- Media storage ---
    # "local" serves from ./uploads for development. "s3" is REQUIRED for real
    # Instagram/Facebook photo publishing (Meta fetches media by public URL).
    STORAGE_BACKEND: str = "local"  # local | s3
    S3_BUCKET: str = "ai-content-media"
    S3_REGION: str = "auto"
    S3_ENDPOINT_URL: str = ""  # empty = AWS; set for R2/MinIO
    S3_ACCESS_KEY_ID: str = ""
    S3_SECRET_ACCESS_KEY: str = ""
    S3_PRESIGN_EXPIRY_SECONDS: int = 1800  # publish-time GET URLs for Meta ingestion
    # Photo links on the app's screens stay the same for this long, so the
    # browser can reuse photos it already downloaded. A link is valid for two
    # windows (max 7 days, so at most 302400 here).
    S3_DISPLAY_LINK_WINDOW_SECONDS: int = 6 * 3600
    MAX_IMAGE_SIZE_MB: int = 25
    MAX_VIDEO_SIZE_MB: int = 100
    MAX_MEDIA_PER_POST: int = 10

    @field_validator("DATABASE_URL")
    @classmethod
    def _asyncpg_driver(cls, v: str) -> str:
        if not v.startswith("postgresql+asyncpg://"):
            raise ValueError("DATABASE_URL must use the asyncpg driver: postgresql+asyncpg://...")
        return v

    @field_validator("FERNET_KEY")
    @classmethod
    def _valid_fernet(cls, v: str) -> str:
        try:
            Fernet(v.encode())
        except Exception as exc:  # noqa: BLE001
            raise ValueError(
                "FERNET_KEY is not a valid Fernet key. Generate one: "
                'python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"'
            ) from exc
        return v

    @model_validator(mode="after")
    def _production_guards(self):
        if self.ENVIRONMENT not in ("development", "staging", "production", "test"):
            # "prod" or "Production" used to switch every check below off, silently.
            raise ValueError("ENVIRONMENT must be one of: development, staging, production, test.")
        if self.ENVIRONMENT == "staging" and (self.SECRET_KEY in _PLACEHOLDER_SECRETS or len(self.SECRET_KEY) < 32):
            raise ValueError("SECRET_KEY is a placeholder or shorter than 32 chars — refusing to start.")
        if self.ENVIRONMENT == "production":
            if self.SECRET_KEY in _PLACEHOLDER_SECRETS or len(self.SECRET_KEY) < 32:
                raise ValueError("SECRET_KEY is a placeholder or shorter than 32 chars — refusing to start in production.")
            if self.DEBUG:
                raise ValueError("DEBUG must be false in production.")
            if not self.COOKIE_SECURE:
                raise ValueError("COOKIE_SECURE must be true in production (HTTPS-only refresh cookie).")
            if self.EMAIL_BACKEND not in ("smtp", "off"):
                # "console" would write password-reset links into the logs.
                raise ValueError("EMAIL_BACKEND must be smtp or off in production.")
            if self.STORAGE_BACKEND != "s3":
                raise ValueError("STORAGE_BACKEND must be s3 in production: local files are open to anyone with the link.")
            if not self.FRONTEND_URL.startswith("https://"):
                raise ValueError("FRONTEND_URL must be an https address in production.")
            if self.AI_PRACTICE_MODE:
                raise ValueError("AI_PRACTICE_MODE must be off in production: customers would get placeholder text.")
        if self.EMAIL_BACKEND not in ("console", "smtp", "off", "memory"):
            raise ValueError("EMAIL_BACKEND must be one of: console, smtp, off, memory.")
        if self.EMAIL_BACKEND == "smtp" and not (self.SMTP_HOST and self.EMAIL_FROM_ADDRESS):
            raise ValueError("EMAIL_BACKEND=smtp needs SMTP_HOST and EMAIL_FROM_ADDRESS.")
        return self

    @property
    def sync_database_url(self) -> str:
        if self.SYNC_DATABASE_URL:
            return self.SYNC_DATABASE_URL
        return self.DATABASE_URL.replace("postgresql+asyncpg://", "postgresql+psycopg2://", 1)

    @property
    def is_production(self) -> bool:
        return self.ENVIRONMENT == "production"

    @property
    def website_url(self) -> str:
        """The public website's address, without a trailing slash."""
        return (self.WEBSITE_URL or self.FRONTEND_URL).rstrip("/")

    @property
    def email_enabled(self) -> bool:
        """Can this server send email at all? (Plans and people can still say no.)"""
        return self.EMAIL_BACKEND != "off"

    @property
    def ai_configured(self) -> bool:
        """Is an AI provider key set, or the practice writer on (never in
        production)? Plans and the kill switch can still say no."""
        return bool(self.ANTHROPIC_API_KEY.strip()) or (self.AI_PRACTICE_MODE and not self.is_production)


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
