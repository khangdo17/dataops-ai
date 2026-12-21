"""Registry persistence: pipelines, sources, credential references. Idempotent seeding."""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from dataops_ai.data_plane.models import (
    Pipeline,
    PipelineConnectorCredential,
    Source,
    SyncState,
)


@dataclass(frozen=True)
class SourceSeed:
    key: str
    display_name: str
    is_optional: bool = False


@dataclass(frozen=True)
class PipelineSeed:
    slug: str
    display_name: str
    run_metadata_table: str
    declared_schedule: str
    interval_seconds: int
    job_timeout_seconds: int
    has_run_id_correlator: bool
    freshness_threshold_seconds: int
    credential_reference: str
    sources: tuple[SourceSeed, ...]
    partial_streak_threshold: int = 3


def get_pipeline_by_id_or_slug(session: Session, ident: str | uuid.UUID) -> Pipeline | None:
    if isinstance(ident, uuid.UUID):
        return session.get(Pipeline, ident)
    try:
        return session.get(Pipeline, uuid.UUID(ident))
    except ValueError:
        return session.scalar(select(Pipeline).where(Pipeline.slug == ident))


def get_pipeline_by_slug(session: Session, slug: str) -> Pipeline | None:
    return session.scalar(select(Pipeline).where(Pipeline.slug == slug))


def list_pipelines(session: Session, *, include_simulated: bool = False) -> list[Pipeline]:
    stmt = select(Pipeline).order_by(Pipeline.slug)
    if not include_simulated:
        stmt = stmt.where(Pipeline.is_simulated.is_(False))
    return list(session.scalars(stmt))


def list_collectable_pipelines(session: Session) -> list[Pipeline]:
    """Real (non-simulated) pipelines; simulated rows have no upstream and no connector."""
    return list_pipelines(session, include_simulated=False)


def list_sources(session: Session, pipeline_id: uuid.UUID) -> list[Source]:
    return list(
        session.scalars(
            select(Source).where(Source.pipeline_id == pipeline_id).order_by(Source.key)
        )
    )


def get_credential_reference(session: Session, pipeline_id: uuid.UUID) -> str | None:
    """The env-var NAME only. Never exposed through the API."""
    return session.scalar(
        select(PipelineConnectorCredential.secret_reference).where(
            PipelineConnectorCredential.pipeline_id == pipeline_id
        )
    )


def seed_pipeline(session: Session, seed: PipelineSeed) -> dict[str, bool]:
    """Create-if-absent for the pipeline, its sources, credential reference and sync_state.

    Never overwrites operator-changed values on re-run (ON CONFLICT DO NOTHING everywhere).
    Returns which parts were newly created.
    """
    created = {"pipeline": False, "sources": False, "credential": False, "sync_state": False}
    pid = session.scalar(
        insert(Pipeline)
        .values(
            slug=seed.slug,
            display_name=seed.display_name,
            repo_url=f"https://example.invalid/{seed.slug}",
            supabase_project_ref=f"unconfigured-{seed.slug}",
            run_metadata_table=seed.run_metadata_table,
            declared_schedule=seed.declared_schedule,
            declared_schedule_interval_seconds=seed.interval_seconds,
            job_timeout_seconds=seed.job_timeout_seconds,
            has_run_id_correlator=seed.has_run_id_correlator,
            partial_streak_threshold=seed.partial_streak_threshold,
            freshness_threshold_seconds=seed.freshness_threshold_seconds,
            is_simulated=False,
        )
        .on_conflict_do_nothing(index_elements=["slug"])
        .returning(Pipeline.id)
    )
    created["pipeline"] = pid is not None
    if pid is None:
        pid = session.scalars(select(Pipeline.id).where(Pipeline.slug == seed.slug)).one()
    for src in seed.sources:
        got = session.scalar(
            insert(Source)
            .values(
                pipeline_id=pid,
                key=src.key,
                display_name=src.display_name,
                is_optional=src.is_optional,
            )
            .on_conflict_do_nothing(index_elements=["pipeline_id", "key"])
            .returning(Source.id)
        )
        created["sources"] = created["sources"] or got is not None
    got = session.scalar(
        insert(PipelineConnectorCredential)
        .values(
            pipeline_id=pid,
            pipeline_is_simulated=False,
            secret_reference=seed.credential_reference,
            credential_kind="supabase_anon_key",
        )
        .on_conflict_do_nothing(index_elements=["pipeline_id"])
        .returning(PipelineConnectorCredential.id)
    )
    created["credential"] = got is not None
    got = session.scalar(
        insert(SyncState)
        .values(pipeline_id=pid)
        .on_conflict_do_nothing(index_elements=["pipeline_id"])
        .returning(SyncState.pipeline_id)
    )
    created["sync_state"] = got is not None
    return created


def set_freshness(session: Session, slug: str, seconds: int) -> bool:
    res = session.execute(
        update(Pipeline).where(Pipeline.slug == slug).values(freshness_threshold_seconds=seconds)
    )
    return bool(res.rowcount)


def set_connector(session: Session, slug: str, project_ref: str) -> bool:
    res = session.execute(
        update(Pipeline)
        .where(Pipeline.slug == slug, Pipeline.is_simulated.is_(False))
        .values(supabase_project_ref=project_ref)
    )
    return bool(res.rowcount)


def set_credential_reference(session: Session, slug: str, reference: str) -> bool:
    pid = session.scalar(select(Pipeline.id).where(Pipeline.slug == slug))
    if pid is None:
        return False
    res = session.execute(
        update(PipelineConnectorCredential)
        .where(PipelineConnectorCredential.pipeline_id == pid)
        .values(secret_reference=reference)
    )
    return bool(res.rowcount)
