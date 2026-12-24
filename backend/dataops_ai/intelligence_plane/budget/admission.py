"""Live-path gates and admission counts (docs/PHASE4_CONTRACT.md sections 2 and 5)."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from dataops_ai.data_plane.models import LlmSetting
from dataops_ai.data_plane.repository import intelligence as repo
from dataops_ai.intelligence_plane.budget.errors import AdmissionRejected, LiveDisabled, NoApiKey
from dataops_ai.intelligence_plane.settings import IntelSettings

# The offline provider costs nothing, so a zero (unset) limit falls back to these conservative
# built-ins instead of refusing the local demo. The live provider has no fallback: 0 refuses.
OFFLINE_FALLBACK = {"concurrent": 2, "per_minute": 30, "per_hour": 300, "per_incident_per_hour": 10}


@dataclass(frozen=True)
class Limits:
    concurrent: int
    per_minute: int
    per_hour: int
    per_incident_per_hour: int


def limits_for(setting: LlmSetting | None, *, offline: bool) -> Limits:
    def pick(value: int | None, key: str) -> int:
        v = int(value or 0)
        return v if v > 0 or not offline else OFFLINE_FALLBACK[key]

    return Limits(
        pick(setting.max_concurrent if setting else 0, "concurrent"),
        pick(setting.max_starts_per_minute if setting else 0, "per_minute"),
        pick(setting.max_starts_per_hour if setting else 0, "per_hour"),
        pick(setting.max_per_incident_per_hour if setting else 0, "per_incident_per_hour"),
    )


def check_live_gates(settings: IntelSettings, *, key_present: bool) -> None:
    """Provider/flag/key gates for a real call. Raises ``LiveDisabled`` or ``NoApiKey``."""
    if settings.llm_provider != "openai" or not settings.llm_live_enabled:
        raise LiveDisabled("LLM_PROVIDER=openai and LLM_LIVE_ENABLED=true are both required")
    if not key_present:
        raise NoApiKey("OPENAI_API_KEY is not set in the environment")


def check_admission(
    session: Session,
    investigation_id: uuid.UUID,
    now: datetime,
    *,
    offline: bool,
    setting: LlmSetting | None = None,
) -> None:
    """Admission counts excluding this investigation itself (it is the one being admitted).
    Call inside the budget lock to be race-free; also callable standalone as an early check."""
    setting = setting if setting is not None else repo.get_setting(session)
    lim = limits_for(setting, offline=offline)
    incident_id = repo.investigation_incident_id(session, investigation_id)
    others_running = _others_running(session, investigation_id)
    if lim.concurrent <= 0 or others_running + 1 > lim.concurrent:
        raise AdmissionRejected(f"concurrent limit {lim.concurrent} reached")
    started_min = _started(session, now - timedelta(minutes=1), None, investigation_id)
    if lim.per_minute <= 0 or started_min + 1 > lim.per_minute:
        raise AdmissionRejected(f"per-minute start limit {lim.per_minute} reached")
    started_hour = _started(session, now - timedelta(hours=1), None, investigation_id)
    if lim.per_hour <= 0 or started_hour + 1 > lim.per_hour:
        raise AdmissionRejected(f"per-hour start limit {lim.per_hour} reached")
    if incident_id is not None:
        per_inc = _started(session, now - timedelta(hours=1), incident_id, investigation_id)
        if lim.per_incident_per_hour <= 0 or per_inc + 1 > lim.per_incident_per_hour:
            raise AdmissionRejected(
                f"per-incident hourly limit {lim.per_incident_per_hour} reached"
            )


def _others_running(session: Session, investigation_id: uuid.UUID) -> int:
    running = repo.count_running(session)
    me = repo.get_investigation(session, investigation_id)
    return running - (1 if me is not None and me.status == "running" else 0)


def _started(
    session: Session, since: datetime, incident_id: uuid.UUID | None, me: uuid.UUID
) -> int:
    n = repo.count_started_since(session, since, incident_id=incident_id)
    row = repo.get_investigation(session, me)
    mine = (
        row is not None
        and row.started_at is not None
        and row.started_at >= since
        and (incident_id is None or row.incident_id == incident_id)
    )
    return n - (1 if mine else 0)
