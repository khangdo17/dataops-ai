"use client";

import Link from "next/link";
import { useState } from "react";
import { IncidentTable } from "@/app/incidents/IncidentTable";
import { AccountPanel } from "@/components/AccountPanel";
import { HealthBadge } from "@/components/HealthBadge";
import { NavBar } from "@/components/NavBar";
import { Protected } from "@/components/Protected";
import { Empty, ErrorNote, Loading, PageHeader, Panel, RunTape } from "@/components/ui";
import { fetchIncidents, fetchOverview, fetchRuns, type OverviewItem } from "@/lib/api";
import { fmtTime } from "@/lib/format";
import { useApi } from "@/lib/useApi";

const TAPE_RUNS = 24;

/** Lower sorts first: failed, then not observable, then stale, then the rest. */
function urgency(p: OverviewItem): number {
  if (p.observed_health === "failed") return 0;
  if (p.observed_health === "unknown") return 1;
  if (p.is_breached === true) return 2;
  return (p.open_incident_count ?? 0) > 0 ? 3 : 4;
}

const plural = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`;

/** One sentence of current state, built only from the overview response. */
function summarise(items: OverviewItem[]): string {
  if (items.length === 0) return "No pipelines registered.";
  const failed = items.filter((p) => p.observed_health === "failed").length;
  const unknown = items.filter((p) => p.observed_health === "unknown").length;
  const stale = items.filter(
    (p) => p.observed_health === "healthy" && p.is_breached === true,
  ).length;
  const incidents = items.reduce((n, p) => n + (p.open_incident_count ?? 0), 0);
  const parts = [
    failed ? plural(failed, "pipeline failed", "pipelines failed") : "",
    unknown ? plural(unknown, "pipeline not observable", "pipelines not observable") : "",
    stale ? plural(stale, "pipeline past its freshness threshold", "pipelines past their freshness threshold") : "",
    incidents
      ? plural(incidents, "open incident on real pipelines", "open incidents on real pipelines")
      : "",
  ].filter(Boolean);
  if (parts.length === 0) {
    return `${items.length === 1 ? "The pipeline is" : `All ${items.length} pipelines are`} healthy, with no open incidents on real pipelines.`;
  }
  return `Needs attention: ${parts.join(", ")}.`;
}

function PipelineTape({ slug, until }: { slug: string; until: string | null }) {
  const { data, error, loading } = useApi(`tape:${slug}`, () =>
    fetchRuns(slug, { limit: TAPE_RUNS }),
  );
  if (loading) return <p className="muted">Loading runs…</p>;
  if (error || !data) return <p className="muted">Run history unavailable.</p>;
  const runs = data.items.flatMap((r) =>
    r.started_at ? [{ id: r.id, started_at: r.started_at, normalized_status: r.normalized_status }] : [],
  );
  return (
    <>
      <RunTape runs={runs} until={until ?? undefined} label={`Last ${runs.length} runs`} />
      {/* The tape is decorative for assistive technology; say the same in text. */}
      {runs.length > 0 && (
        <p className="sr-only">
          {runs.map((r) => `${fmtTime(r.started_at)} ${r.normalized_status}`).join("; ")}
        </p>
      )}
    </>
  );
}

function PipelineRows({ items }: { items: OverviewItem[] }) {
  return (
    <ul className="plain">
      {[...items]
        .sort((a, b) => urgency(a) - urgency(b))
        .map((p) => (
          <li key={p.pipeline_id} className="pipe-row">
            <div className="pipe-row-facts">
              <h3>
                <Link href={`/pipelines/${encodeURIComponent(p.slug)}`}>{p.display_name}</Link>
              </h3>
              <HealthBadge health={p.observed_health} />
              {p.is_breached === true && <span className="breach">freshness breached</span>}
              <span className="muted">
                <Link href={`/incidents?pipeline_id=${encodeURIComponent(p.pipeline_id)}`}>
                  {plural(p.open_incident_count ?? 0, "open incident", "open incidents")}
                </Link>
              </span>
              <span className="muted">Last synced {fmtTime(p.last_synced_at)}</span>
            </div>
            <PipelineTape slug={p.slug} until={p.last_synced_at} />
          </li>
        ))}
    </ul>
  );
}

function Overview() {
  const [attempt, setAttempt] = useState(0);
  const overview = useApi(`overview:${attempt}`, fetchOverview);
  const incidents = useApi(`overview:incidents:${attempt}`, () =>
    fetchIncidents({ limit: 10, openOnly: true }),
  );
  const pipelines = overview.data?.items;
  const open = incidents.data?.items;

  return (
    <>
      <PageHeader title="Overview" lede={pipelines ? summarise(pipelines) : undefined} />
      {(overview.error || incidents.error) && (
        <ErrorNote onRetry={() => setAttempt((n) => n + 1)}>Could not load the overview.</ErrorNote>
      )}
      <Panel title="Pipelines" label="Pipelines">
        {overview.loading && <Loading>Loading pipelines…</Loading>}
        {pipelines && pipelines.length === 0 && <Empty>No pipelines registered.</Empty>}
        {pipelines && pipelines.length > 0 && <PipelineRows items={pipelines} />}
      </Panel>
      <Panel
        title="Latest open incidents"
        label="Latest open incidents"
        aside={<Link href="/incidents">All incidents</Link>}
      >
        {incidents.loading && <Loading>Loading incidents…</Loading>}
        {open && open.length === 0 && <Empty>No open incidents.</Empty>}
        {open && open.length > 0 && <IncidentTable rows={open} caption="Latest open incidents" />}
      </Panel>
      <AccountPanel />
    </>
  );
}

export default function OverviewPage() {
  return (
    <Protected>
      <main className="wide">
        <NavBar />
        <Overview />
      </main>
    </Protected>
  );
}
