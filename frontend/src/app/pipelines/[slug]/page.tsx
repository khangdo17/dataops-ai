"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useState } from "react";
import { HealthBadge } from "@/components/HealthBadge";
import { Protected } from "@/components/Protected";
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
    <section className="card" aria-labelledby="fresh-title">
      <h2 id="fresh-title">Freshness</h2>
      <p>
        <HealthBadge health={f.observed_health} />
      </p>
      {f.observed_health === "unknown" && (
        <p className="muted">
          DataOps AI cannot currently observe this pipeline, so freshness is not evaluated. This is
          not a pipeline failure.
        </p>
      )}
      <dl>
        <dt>Last known run</dt>
        <dd>{fmtTime(f.last_known_run_at)}</dd>
        <dt>Freshness threshold</dt>
        <dd>{thresholdLabel}</dd>
        <dt>Threshold breached</dt>
        <dd>{f.is_breached === null ? "not evaluated" : f.is_breached ? "yes" : "no"}</dd>
      </dl>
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
    </section>
  );
}

function RunSources({ slug, runId }: { slug: string; runId: string }) {
  const { data, error, loading } = useApi(`src:${slug}:${runId}`, () => fetchRunSources(slug, runId));
  if (loading) return <p className="muted">Loading source results…</p>;
  if (error) return <p className="error">Could not load source results.</p>;
  if (!data || data.items.length === 0) return <p className="muted">No per-source results.</p>;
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

function RunsTable({ slug }: { slug: string }) {
  const { reportUnavailable } = useAuth();
  const first = useApi(`runs:${slug}`, () => fetchRuns(slug, { limit: PAGE_SIZE }));
  const [extra, setExtra] = useState<RunSummary[]>([]);
  const [cursor, setCursor] = useState<string | null | undefined>(undefined);
  const [moreBusy, setMoreBusy] = useState(false);
  const [moreError, setMoreError] = useState(false);
  const [open, setOpen] = useState<string | null>(null);

  // Cursor chain: until "load more" is used, the first page's cursor applies.
  const nextCursor = cursor === undefined ? (first.data?.next_cursor ?? null) : cursor;
  const rows = [...(first.data?.items ?? []), ...extra];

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
    <section className="card" aria-labelledby="runs-title">
      <h2 id="runs-title">Recent runs</h2>
      {first.loading && (
        <p role="status" className="muted">
          Loading runs…
        </p>
      )}
      {first.error && (
        <p role="alert" className="error">
          Could not load runs.
        </p>
      )}
      {first.data && rows.length === 0 && <p className="muted">No runs collected yet.</p>}
      {rows.length > 0 && (
        <table>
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
      )}
      {moreError && (
        <p role="alert" className="error">
          Could not load more runs.
        </p>
      )}
      {nextCursor && (
        <div className="actions">
          <button type="button" className="secondary" onClick={loadMore} disabled={moreBusy}>
            {moreBusy ? "Loading…" : "Load more"}
          </button>
        </div>
      )}
    </section>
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
        <td>{fmtTime(run.started_at)}</td>
        <td>{run.normalized_status}</td>
        <td>{fmtDuration(run.duration_ms)}</td>
        <td>
          {run.rows_processed ?? "—"}
          {run.rows_failed ? ` (${run.rows_failed} failed)` : ""}
        </td>
        <td>{run.error_summary ?? "—"}</td>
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
  const pipeline = useApi(`pipeline:${slug}`, () => fetchPipeline(slug));
  const fresh = useApi(`fresh:${slug}`, () => fetchFreshness(slug));
  return (
    <main className="wide">
      <p>
        <Link href="/pipelines">← All pipelines</Link>
      </p>
      {pipeline.error && (
        <p role="alert" className="error">
          {(pipeline.error as { status?: number }).status === 404
            ? "Pipeline not found."
            : "Could not load the pipeline."}
        </p>
      )}
      {pipeline.data && (
        <section className="card" aria-labelledby="pipe-title">
          <h1 id="pipe-title">{pipeline.data.display_name}</h1>
          <dl>
            <dt>Slug</dt>
            <dd>{pipeline.data.slug}</dd>
            <dt>Expected interval</dt>
            <dd>{fmtSeconds(pipeline.data.declared_schedule_interval_seconds)}</dd>
            <dt>Job timeout</dt>
            <dd>{fmtSeconds(pipeline.data.job_timeout_seconds)}</dd>
          </dl>
        </section>
      )}
      {fresh.error && !pipeline.error && (
        <p role="alert" className="error">
          Could not load freshness.
        </p>
      )}
      {fresh.data && (
        <FreshnessPanel
          f={fresh.data}
          thresholdLabel={fmtSeconds(fresh.data.freshness_threshold_seconds)}
        />
      )}
      {!pipeline.error && <RunsTable slug={slug} />}
    </main>
  );
}

export default function PipelineDetailPage() {
  const params = useParams<{ slug: string }>();
  return <Protected>{params?.slug ? <Detail slug={params.slug} /> : null}</Protected>;
}
