"use client";

import { useParams } from "next/navigation";
import { useState } from "react";
import { HealthBadge } from "@/components/HealthBadge";
import { Protected } from "@/components/Protected";
import { AppShell } from "@/components/shell/AppShell";
import { Empty, ErrorNote, Loading, PageHeader, Panel, RunTape, SimTag } from "@/components/ui";
import {
  fetchFreshness,
  fetchPipeline,
  fetchRunSources,
  fetchRuns,
  isUnavailableError,
  type Freshness,
  type RunSummary,
} from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { fmtDuration, fmtSeconds, fmtTime } from "@/lib/format";
import { useApi } from "@/lib/useApi";

const PAGE_SIZE = 20;

function FreshnessPanel({ f, thresholdLabel }: { f: Freshness; thresholdLabel: string }) {
  const c = f.connector_health;
  return (
    <Panel title="Freshness" label="Freshness" aside={<HealthBadge health={f.observed_health} />}>
      {f.observed_health === "unknown" && (
        <p className="muted">
          DataOps AI cannot currently observe this pipeline, so freshness is not evaluated. This is
          not a pipeline failure.
        </p>
      )}
      {f.observed_health === "failed" && (
        <p className="muted">
          The health check counts this as breached when the latest run failed or got stuck, or when
          no run arrived within the threshold.
        </p>
      )}
      <div className="fact-columns">
        <dl>
          <dt>Last known run</dt>
          <dd>{fmtTime(f.last_known_run_at)}</dd>
          <dt>Freshness threshold</dt>
          <dd>{thresholdLabel}</dd>
          <dt>Threshold breached</dt>
          <dd>{f.is_breached === null ? "not evaluated" : f.is_breached ? "yes" : "no"}</dd>
        </dl>
        <div>
          <h3>Connector health</h3>
          <dl>
            <dt>Status</dt>
            <dd>{c.status}</dd>
            <dt>Consecutive poll failures</dt>
            <dd>{c.consecutive_poll_failures}</dd>
            <dt>Last successful poll</dt>
            <dd>{fmtTime(c.last_successful_poll_at)}</dd>
            {c.last_poll_error && (
              <>
                <dt>Last poll error</dt>
                {/* Upstream text is untrusted: rendered as text only. */}
                <dd>{c.last_poll_error}</dd>
              </>
            )}
          </dl>
        </div>
      </div>
    </Panel>
  );
}

function RunSources({ slug, runId }: { slug: string; runId: string }) {
  const { data, error, loading } = useApi(`src:${slug}:${runId}`, () => fetchRunSources(slug, runId));
  if (loading) return <Loading>Loading source results…</Loading>;
  if (error) return <ErrorNote>Could not load source results.</ErrorNote>;
  if (!data || data.items.length === 0) return <Empty>No per-source results.</Empty>;
  return (
    <table className="nested">
      <thead>
        <tr>
          <th scope="col">Source</th>
          <th scope="col">Status</th>
          <th scope="col">API calls</th>
          <th scope="col">Rows written</th>
          <th scope="col">Error</th>
        </tr>
      </thead>
      <tbody>
        {data.items.map((s) => (
          <tr key={s.source}>
            <th scope="row">{s.source}</th>
            <td>{s.status}</td>
            <td>{s.api_calls ?? "—"}</td>
            <td>{s.rows_written ?? "—"}</td>
            <td>{s.error_message ?? "—"}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function RunsTable({
  slug,
  until,
  freshness,
}: {
  slug: string;
  until?: string;
  freshness?: { thresholdSeconds: number; evaluated: boolean };
}) {
  const { reportUnavailable } = useAuth();
  const [attempt, setAttempt] = useState(0);
  const first = useApi(`runs:${slug}:${attempt}`, () => fetchRuns(slug, { limit: PAGE_SIZE }));
  const [extra, setExtra] = useState<RunSummary[]>([]);
  const [cursor, setCursor] = useState<string | null | undefined>(undefined);
  const [moreBusy, setMoreBusy] = useState(false);
  const [moreError, setMoreError] = useState(false);
  const [open, setOpen] = useState<string | null>(null);

  // Cursor chain: until "load more" is used, the first page's cursor applies.
  const nextCursor = cursor === undefined ? (first.data?.next_cursor ?? null) : cursor;
  const rows = [...(first.data?.items ?? []), ...extra];

  const tape = rows.flatMap((r) =>
    r.started_at
      ? [
          {
            id: r.id,
            started_at: r.started_at,
            ended_at: r.ended_at,
            normalized_status: r.normalized_status,
          },
        ]
      : [],
  );

  async function loadMore() {
    if (!nextCursor) return;
    setMoreBusy(true);
    setMoreError(false);
    try {
      const page = await fetchRuns(slug, { limit: PAGE_SIZE, cursor: nextCursor });
      setExtra((e) => [...e, ...page.items]);
      setCursor(page.next_cursor);
    } catch (e) {
      if (isUnavailableError(e)) reportUnavailable();
      setMoreError(true);
    } finally {
      setMoreBusy(false);
    }
  }

  return (
    <Panel title="Recent runs" label="Recent runs">
      {first.loading && <Loading>Loading runs…</Loading>}
      {first.error && (
        <ErrorNote onRetry={() => setAttempt((n) => n + 1)}>Could not load runs.</ErrorNote>
      )}
      {first.data && rows.length === 0 && <Empty>No runs collected yet.</Empty>}
      {tape.length > 0 && (
        <div className="run-history">
          <RunTape
            runs={tape}
            until={until}
            freshness={freshness}
            label={`${tape.length} loaded runs`}
          />
          <p className="muted">
            Each mark is a run at its start time. Height and colour show its status.
          </p>
        </div>
      )}
      {rows.length > 0 && (
        <div className="scroll">
          <table className="cards">
            <thead>
              <tr>
                <th scope="col">Started</th>
                <th scope="col">Status</th>
                <th scope="col">Duration</th>
                <th scope="col">Rows</th>
                <th scope="col">Summary</th>
                <th scope="col">Sources</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <RunRow
                  key={r.id}
                  run={r}
                  slug={slug}
                  expanded={open === r.id}
                  onToggle={() => setOpen(open === r.id ? null : r.id)}
                />
              ))}
            </tbody>
          </table>
        </div>
      )}
      {moreError && <ErrorNote>Could not load more runs.</ErrorNote>}
      {nextCursor && (
        <div className="actions">
          <button type="button" className="secondary" onClick={loadMore} disabled={moreBusy}>
            {moreBusy ? "Loading…" : "Load more"}
          </button>
        </div>
      )}
    </Panel>
  );
}

function RunRow({
  run,
  slug,
  expanded,
  onToggle,
}: {
  run: RunSummary;
  slug: string;
  expanded: boolean;
  onToggle: () => void;
}) {
  const panelId = `run-src-${run.id}`;
  return (
    <>
      <tr>
        <td className="nowrap">{fmtTime(run.started_at)}</td>
        <td>
          <span className={`run-status run-status-${run.normalized_status}`}>
            {run.normalized_status}
          </span>
        </td>
        <td data-label="Duration">{fmtDuration(run.duration_ms)}</td>
        <td data-label="Rows">
          {run.rows_processed ?? "—"}
          {run.rows_failed ? ` (${run.rows_failed} failed)` : ""}
        </td>
        <td data-label="Summary">{run.error_summary ?? "—"}</td>
        <td>
          <button
            type="button"
            className="secondary"
            aria-expanded={expanded}
            aria-controls={panelId}
            onClick={onToggle}
          >
            {expanded ? "Hide" : "Show"}
            <span className="sr-only"> source results for run starting {fmtTime(run.started_at)}</span>
          </button>
        </td>
      </tr>
      {expanded && (
        <tr id={panelId}>
          <td colSpan={6}>
            <RunSources slug={slug} runId={run.id} />
          </td>
        </tr>
      )}
    </>
  );
}

function Detail({ slug }: { slug: string }) {
  const [attempt, setAttempt] = useState(0);
  const pipeline = useApi(`pipeline:${slug}:${attempt}`, () => fetchPipeline(slug));
  const fresh = useApi(`fresh:${slug}:${attempt}`, () => fetchFreshness(slug));
  const retry = () => setAttempt((n) => n + 1);
  const notFound = (pipeline.error as { status?: number } | null)?.status === 404;
  const p = pipeline.data;
  return (
    <AppShell
      crumbs={[{ label: "Pipelines", href: "/pipelines" }, { label: p?.display_name ?? "Pipeline" }]}
    >
      {pipeline.loading && <Loading>Loading pipeline…</Loading>}
      {pipeline.error && (
        <ErrorNote onRetry={notFound ? undefined : retry}>
          {notFound ? "Pipeline not found." : "Could not load the pipeline."}
        </ErrorNote>
      )}
      {p && (
        <PageHeader
          title={p.display_name}
          lede={p.is_simulated ? <SimTag /> : undefined}
        >
          <dl className="header-facts">
            <div>
              <dt>Slug</dt>
              <dd>{p.slug}</dd>
            </div>
            <div>
              <dt>Expected interval</dt>
              <dd>{fmtSeconds(p.declared_schedule_interval_seconds)}</dd>
            </div>
            <div>
              <dt>Job timeout</dt>
              <dd>{fmtSeconds(p.job_timeout_seconds)}</dd>
            </div>
          </dl>
        </PageHeader>
      )}
      {fresh.error && !pipeline.error && (
        <ErrorNote onRetry={retry}>Could not load freshness.</ErrorNote>
      )}
      {fresh.data && (
        <FreshnessPanel
          f={fresh.data}
          thresholdLabel={fmtSeconds(fresh.data.freshness_threshold_seconds)}
        />
      )}
      {!pipeline.error && (
        <RunsTable
          slug={slug}
          until={fresh.data?.connector_health.last_successful_poll_at ?? undefined}
          freshness={
            fresh.data
              ? {
                  thresholdSeconds: fresh.data.freshness_threshold_seconds,
                  evaluated: fresh.data.is_breached !== null,
                }
              : undefined
          }
        />
      )}
    </AppShell>
  );
}

export default function PipelineDetailPage() {
  const params = useParams<{ slug: string }>();
  return <Protected>{params?.slug ? <Detail slug={params.slug} /> : null}</Protected>;
}
