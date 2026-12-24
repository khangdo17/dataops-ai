"""Recovery and simulation request/response models."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

ActionType = Literal["advisory_retry", "force_finalize_stuck_run", "acknowledge_and_monitor"]


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ProposeIn(_In):
    action_type: ActionType
    affected_source_keys: list[str] | None = Field(default=None, max_length=20)
    source_investigation_id: uuid.UUID | None = None
    simulated_outcome: Literal["recover", "fail"] | None = None


class RejectIn(_In):
    reason: str = Field(max_length=1000)


class ExecuteIn(_In):
    attestation: str | None = Field(default=None, max_length=1000)


class SimulationStartIn(_In):
    scenario_key: str = Field(max_length=64)
    pipeline_template: str = Field(default="air_quality", max_length=64)


class RecommendationOut(BaseModel):
    action_type: str
    rationale: str
    deep_link: str | None
    copyable_command: str | None


class RecommendationsOut(BaseModel):
    incident_id: uuid.UUID
    can_propose: bool
    affected_source_keys: list[str]
    items: list[RecommendationOut]


class RecoveryActionOut(BaseModel):
    id: uuid.UUID
    incident_id: uuid.UUID
    pipeline_id: uuid.UUID
    pipeline_slug: str | None = None
    is_simulated: bool
    action_type: str
    executor: str
    status: str
    proposed_by: str
    source_investigation_id: uuid.UUID | None
    target_run_id: uuid.UUID | None
    affected_source_keys: list[str]
    rationale: str
    deep_link: str | None
    copyable_command: str | None
    proposed_at: datetime
    approved_at: datetime | None
    rejected_at: datetime | None
    rejection_reason: str | None
    executed_at: datetime | None
    execution_attestation: str | None
    validated_at: datetime | None
    validation_result: str | None
    validation_detail: dict[str, Any] | None


class AuditEventOut(BaseModel):
    id: uuid.UUID
    from_status: str | None
    to_status: str
    actor: str
    occurred_at: datetime
    detail: dict[str, Any]


class ScenarioOut(BaseModel):
    key: str
    title: str
    description: str
    incident_type: str


class TemplateOut(BaseModel):
    key: str
    display_name: str


class ScenarioCatalogueOut(BaseModel):
    scenarios: list[ScenarioOut]
    pipeline_templates: list[TemplateOut]


class SimulationRunOut(BaseModel):
    id: uuid.UUID
    scenario_key: str
    pipeline_id: uuid.UUID
    pipeline_slug: str
    status: str
    started_at: datetime
    resulting_incident_id: uuid.UUID | None
    cleaned_up_at: datetime | None
