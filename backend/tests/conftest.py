"""Test fixtures. Environment is set BEFORE any app import."""
import os
from pathlib import Path

from cryptography.fernet import Fernet


def _postgres_port() -> str:
    """The port docker compose publishes the database on: POSTGRES_PORT from the
    environment or backend/.env, else 5432. The integration tests drop and recreate
    their database, so they must not reach another PostgreSQL that owns 5432."""
    if port := os.environ.get("POSTGRES_PORT"):
        return port
    env_file = Path(__file__).resolve().parents[1] / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            if line.startswith("POSTGRES_PORT="):
                return line.split("=", 1)[1].strip().strip("\"'") or "5432"
    return "5432"


os.environ.setdefault("ENVIRONMENT", "test")
os.environ.setdefault("DEBUG", "true")
os.environ.setdefault("COOKIE_SECURE", "false")
os.environ.setdefault("SECRET_KEY", "test-secret-key-at-least-32-characters-long")
os.environ.setdefault("FERNET_KEY", Fernet.generate_key().decode())
os.environ.setdefault("DATABASE_URL", f"postgresql+asyncpg://postgres:postgres@localhost:{_postgres_port()}/ai_content_test")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/1")
# Emails are kept in app.services.email.SENT instead of being sent.
os.environ.setdefault("EMAIL_BACKEND", "memory")
os.environ.setdefault("META_APP_ID", "test-app-id")
os.environ.setdefault("META_APP_SECRET", "test-app-secret")
# Never the bucket in a developer's .env: tests upload and delete files.
os.environ["STORAGE_BACKEND"] = "local"
# Off as in a new installation, whatever a developer's .env says.
os.environ["META_INSIGHTS_ENABLED"] = "false"
# Integration tests register many users from one client IP.
os.environ.setdefault("RATE_LIMIT_AUTH_ATTEMPTS", "10000")
# ...and routes without a workspace in the path are limited per IP too.
os.environ.setdefault("RATE_LIMIT_WORKSPACE_PER_MINUTE", "100000")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402


@pytest.fixture(scope="session")
def client() -> TestClient:
    """App without external dependencies (ENVIRONMENT=test skips dev create_all)."""
    from app.main import app

    with TestClient(app) as c:
        yield c
