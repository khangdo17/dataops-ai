"""Application settings (pydantic-settings). Fails fast on weak secrets outside dev."""

from __future__ import annotations

import secrets
from functools import lru_cache
from typing import Literal

from pydantic import BaseModel, Field, model_validator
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


class IntelligenceFields(BaseModel):
    """Phase 4 settings (ADR 0012). Everything defaults to off / fail-closed / offline."""

    intelligence_enabled: bool = False  # AI plane off: detection and everything else unaffected
    llm_provider: Literal["offline", "openai"] = "offline"  # offline = deterministic, zero cost
    llm_live_enabled: bool = False  # second switch: a real provider call needs this too
    llm_model_investigation: str = "gpt-6-luna"  # proposed, unapproved (docs/AI_MODEL_SELECTION.md)
    llm_model_investigation_alt: str = "gpt-6.2-sol"  # never auto-selected
    llm_model_embedding: str = "text-embedding-3-small"
    embedding_dimensions: int = 1536  # the pgvector column is fixed at 1536
    llm_reasoning_effort: Literal["none", "low", "medium", "high", "xhigh", "max"] = "low"
    llm_max_input_tokens: int = Field(default=16000, ge=1000, le=200000)
    llm_max_output_tokens: int = Field(default=16000, ge=500, le=128000)  # includes reasoning
    llm_timeout_seconds: int = Field(default=45, ge=5, le=300)
    llm_transport_retries: int = Field(default=1, ge=0, le=3)
    llm_content_retries: int = Field(default=1, ge=0, le=2)
    intel_workers: int = Field(default=2, ge=1, le=8)
    intel_lease_seconds: int = Field(default=120, ge=30, le=3600)
    retrieval_top_k: int = Field(default=6, ge=1, le=20)
    retrieval_min_score: float = Field(default=0.15, ge=0.0, le=1.0)
    evidence_max_blocks: int = Field(default=24, ge=4, le=64)
    # Phase 4.1 retrieval controls, selected on development/validation data only (eval/RESULTS.md)
    retrieval_min_informative_terms: int = Field(
        default=2, ge=0, le=6
    )  # 0 disables the abstention gate
    retrieval_generic_df_ratio: float = Field(default=0.5, ge=0.05, le=1.0)
    retrieval_vector_rel_cut: float = Field(default=0.5, ge=0.0, le=0.95)
    retrieval_type_boost: float = Field(default=1.5, ge=1.0, le=5.0)
    # Phase 4.2 mechanisms: all OFF by default until calibrated on development/validation data
    retrieval_vector_min_score: float | None = Field(default=None, ge=0.0, le=1.0)
    retrieval_corroborate_below: float = Field(default=0.35, ge=0.0, le=1.0)
    retrieval_instruction_guard: bool = True
    retrieval_min_history_slots: int = Field(default=0, ge=0, le=5)
    retrieval_history_same_type_only: bool = True
    retrieval_max_history_slots: int | None = Field(default=2, ge=0, le=10)
    retrieval_query_style: str = Field(default="full", pattern="^(full|compact)$")
    retrieval_fusion: str = Field(default="rrf", pattern="^(rrf|score)$")

    @model_validator(mode="after")
    def _check_embedding_dims(self) -> IntelligenceFields:
        if self.embedding_dimensions != 1536:
            raise ValueError("EMBEDDING_DIMENSIONS must be 1536 (the column is vector(1536))")
        return self


class Settings(IntelligenceFields, BaseSettings):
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
    # --- public-exposure controls (docs/DEPLOYMENT.md) ---
    # The one edge-written header that carries the client address; empty = use the socket peer.
    client_ip_header: str = ""
    # Required by /readyz in prod (it wakes the database). Unset in prod = /readyz disabled.
    readiness_token: str | None = None
    # Per client per minute. None = 240 / 20 in prod, off elsewhere. 0 = off.
    rate_limit_per_minute: int | None = Field(default=None, ge=0)
    auth_rate_limit_per_minute: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _validate(self) -> Settings:
        prod = self.app_env == "prod"
        if self.rate_limit_per_minute is None:
            self.rate_limit_per_minute = 240 if prod else 0
        if self.auth_rate_limit_per_minute is None:
            self.auth_rate_limit_per_minute = 20 if prod else 0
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


class DatabaseSettings(IntelligenceFields, BaseSettings):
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
