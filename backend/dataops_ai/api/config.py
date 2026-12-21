"""Application settings (pydantic-settings). Fails fast on weak secrets outside dev."""

from __future__ import annotations

import secrets
from functools import lru_cache
from typing import Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_PLACEHOLDER_MARKERS = (
    "changeme",
    "change-me",
    "change_me",
    "placeholder",
    "replace",
    "your-secret",
    "your_secret",
    "yoursecret",
    "example",
    "dummy",
    "insecure",
    "todo",
)
MIN_JWT_SECRET_LENGTH = 32
DEFAULT_DEV_DATABASE_URL = "postgresql+psycopg://dataops:dataops@localhost:5432/dataops"


def jwt_secret_problem(secret: str | None) -> str | None:
    """Return a reason the secret is unacceptable, or None. Never echoes the secret."""
    if not secret:
        return "JWT_SECRET is not set"
    if len(secret) < MIN_JWT_SECRET_LENGTH:
        return f"JWT_SECRET must be at least {MIN_JWT_SECRET_LENGTH} characters"
    lowered = secret.lower()
    if any(marker in lowered for marker in _PLACEHOLDER_MARKERS):
        return "JWT_SECRET looks like a placeholder value"
    if len(set(secret)) < 8:
        return "JWT_SECRET has too little entropy"
    return None


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=None, extra="ignore", case_sensitive=False, hide_input_in_errors=True
    )

    app_env: Literal["dev", "test", "prod"] = "dev"
    database_url: str | None = None
    jwt_secret: str | None = None
    access_token_ttl_seconds: int = Field(default=900, gt=0)
    refresh_token_ttl_days: int = Field(default=7, gt=0)
    cookie_secure: bool = False
    cors_allowed_origins: str = "http://localhost:3000"
    bootstrap_admin_email: str | None = None
    bootstrap_admin_password: str | None = None
    # Exactly one scheduler owner at a time (docs/adr/0007): "off" | "local" (in-process
    # APScheduler) | "external" (GitHub Actions invokes `python -m dataops_ai.cli jobs run`).
    scheduler_mode: Literal["off", "local", "external"] = "off"
    # --- Phase 2 collection guards (ADR 0009). All default to the safe value. ---
    collection_enabled: bool = False  # kill switch: jobs collect nothing when false
    connector_mode: Literal["fixture", "http"] = "fixture"  # fixture = synthetic data, no network
    allow_upstream_access: bool = False  # must be true for connector_mode="http"
    # Unpooled connection (needed for session-level advisory locks behind a transaction pooler).
    database_url_direct: str | None = None

    @model_validator(mode="after")
    def _validate(self) -> Settings:
        if self.app_env == "dev":
            if not self.database_url:
                self.database_url = DEFAULT_DEV_DATABASE_URL
            if not self.jwt_secret:
                # Dev-only: an ephemeral per-process secret (sessions die on restart).
                self.jwt_secret = secrets.token_urlsafe(48)
        else:
            if not self.database_url:
                raise ValueError("DATABASE_URL is required when APP_ENV is not 'dev'")
            problem = jwt_secret_problem(self.jwt_secret)
            if problem:
                raise ValueError(f"{problem} (required when APP_ENV is not 'dev')")
        if self.app_env == "prod":
            # Never weaken auth to make a deployment work (docs/adr/0006): production cookies are
            # Secure and the only allowed origins are explicit https origins.
            if not self.cookie_secure:
                raise ValueError("COOKIE_SECURE must be true when APP_ENV is 'prod'")
            if any(not o.startswith("https://") for o in self.cors_origins):
                raise ValueError(
                    "CORS_ALLOWED_ORIGINS must be https:// origins when APP_ENV is 'prod'"
                )
        if self.connector_mode == "http" and not self.allow_upstream_access:
            raise ValueError("CONNECTOR_MODE=http requires ALLOW_UPSTREAM_ACCESS=true")
        if "*" in self.cors_origins:
            raise ValueError("CORS_ALLOWED_ORIGINS must be an explicit list, never '*'")
        return self

    @property
    def cors_origins(self) -> list[str]:
        return [o.strip() for o in self.cors_allowed_origins.split(",") if o.strip()]


class DatabaseSettings(BaseSettings):
    """Minimal settings for the CLI/bootstrap: no JWT secret needed."""

    model_config = SettingsConfigDict(
        env_file=None, extra="ignore", case_sensitive=False, hide_input_in_errors=True
    )

    database_url: str | None = None
    database_url_direct: str | None = None
    scheduler_mode: Literal["off", "local", "external"] = "off"
    collection_enabled: bool = False
    connector_mode: Literal["fixture", "http"] = "fixture"
    allow_upstream_access: bool = False
    bootstrap_admin_email: str | None = None
    bootstrap_admin_password: str | None = None


@lru_cache
def get_settings() -> Settings:
    return Settings()
