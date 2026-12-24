"""Response/request models for the Phase 4 investigation API (docs/PHASE4_CONTRACT.md section 9).

All AI-derived text is returned as plain strings; the frontend renders it as text only.
Never carries key material, ``dedup_key`` or price secrets.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

CONFIDENCE_NOTE = "heuristic, not a probability"


class InvestigationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model: Literal["default", "alt"] | None = None


class UsageOut(BaseModel):
    input_tokens: int | None = None
    cached_input_tokens: int | None = None
    output_tokens: int | None = None
    reasoning_tokens: int | None = None
    cost_usd: float | None = None
    cost_basis: Literal["computed_from_config"] = "computed_from_config"


class InvestigationOut(BaseModel):
    id: uuid.UUID
    incident_id: uuid.UUID
    status: Literal["pending", "running", "completed", "failed"]
    outcome: Literal["hypotheses", "insufficient_evidence", "degraded"] | None = None
    provider: str | None = None
    model: str | None = None
    prompt_version: str | None = None
    schema_version: str | None = None
    confidence_level: Literal["low", "medium", "high"] | None = None
    confidence_note: str = CONFIDENCE_NOTE
    result: dict[str, Any] | None = None
    evidence: list[dict[str, Any]] = []
    retrieved: list[dict[str, Any]] = []
    citation_validation: dict[str, Any] | None = None
    error_code: str | None = None
    error_detail: str | None = None
    usage: UsageOut | None = None
    latency_ms: int | None = None
    is_simulated: bool = False
    created_at: datetime | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None


class InvestigationCreated(BaseModel):
    investigation: InvestigationOut
    created: bool
    cached: bool


class ModelsOut(BaseModel):
    investigation: str
    alt: str | None = None
    embedding: str


class BudgetsOut(BaseModel):
    daily: float | None = None
    monthly: float | None = None
    eval: float | None = None


class PeriodOut(BaseModel):
    day: float | None = None
    month: float | None = None


class IntelligenceStatusOut(BaseModel):
    enabled: bool
    provider: str
    live_enabled: bool
    live_ready: bool
    reasons: list[str] = []
    models: ModelsOut
    prices_as_of: str | None = None
    budgets: BudgetsOut
    spent: PeriodOut
    remaining: PeriodOut
    uncertain_usd: float | None = None
    workers: int
