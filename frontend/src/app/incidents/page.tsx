"use client";

import { useState } from "react";
import { Protected } from "@/components/Protected";
import { AppShell } from "@/components/shell/AppShell";
import { Empty, ErrorNote, Loading, PageHeader, Panel } from "@/components/ui";
import { fetchIncidents, isUnavailableError, type Incident } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { useApi } from "@/lib/useApi";
import { IncidentTable } from "./IncidentTable";

const PAGE_SIZE = 20;

function initialOpenOnly(): boolean {
  if (typeof window === "undefined") return true;
  return new URLSearchParams(window.location.search).get("open_only") !== "false";
}

function initialPipeline(): string | undefined {
  if (typeof window === "undefined") return undefined;
  return new URLSearchParams(window.location.search).get("pipeline_id") ?? undefined;
}

function IncidentList() {
  const { reportUnavailable } = useAuth();
  const [openOnly, setOpenOnly] = useState(initialOpenOnly);
  const [pipelineId] = useState(initialPipeline);
  const [attempt, setAttempt] = useState(0);
  const first = useApi(`incidents:${openOnly}:${pipelineId ?? ""}:${attempt}`, () =>
    fetchIncidents({ limit: PAGE_SIZE, openOnly, pipelineId }),
  );
  const [extra, setExtra] = useState<{ key: string; rows: Incident[]; cursor: string | null }>();
  const [busy, setBusy] = useState(false);
  const [moreError, setMoreError] = useState(false);

  const key = `${openOnly}`;
  const more = extra && extra.key === key ? extra : undefined;
  const nextCursor = more ? more.cursor : (first.data?.next_cursor ?? null);
  const rows = [...(first.data?.items ?? []), ...(more?.rows ?? [])];

  async function loadMore() {
    if (!nextCursor) return;
    setBusy(true);
    setMoreError(false);
    try {
      const page = await fetchIncidents({ limit: PAGE_SIZE, cursor: nextCursor, openOnly, pipelineId });
      setExtra({ key, rows: [...(more?.rows ?? []), ...page.items], cursor: page.next_cursor });
    } catch (e) {
      if (isUnavailableError(e)) reportUnavailable();
      setMoreError(true);
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <PageHeader
        title="Incidents"
        lede={
          pipelineId
            ? "Showing one pipeline. Times are UTC."
            : "Detected by deterministic rules, newest first. Times are UTC."
        }
      >
        <div className="segmented" role="group" aria-label="Filter incidents">
          <button
            type="button"
            className="secondary"
            aria-pressed={openOnly}
            onClick={() => setOpenOnly(true)}
          >
            Open
          </button>
          <button
            type="button"
            className="secondary"
            aria-pressed={!openOnly}
            onClick={() => setOpenOnly(false)}
          >
            All
          </button>
        </div>
      </PageHeader>
      <Panel label="Incident list">
        {first.loading && <Loading>Loading incidents…</Loading>}
        {first.error && (
          <ErrorNote onRetry={() => setAttempt((n) => n + 1)}>Could not load incidents.</ErrorNote>
        )}
        {first.data && rows.length === 0 && <Empty>No incidents.</Empty>}
        {rows.length > 0 && <IncidentTable rows={rows} caption="Incidents" />}
        {moreError && <ErrorNote>Could not load more incidents.</ErrorNote>}
        {nextCursor && (
          <div className="actions">
            <button type="button" className="secondary" onClick={loadMore} disabled={busy}>
              {busy ? "Loading…" : "Load more"}
            </button>
          </div>
        )}
      </Panel>
    </>
  );
}

export default function IncidentsPage() {
  return (
    <Protected>
      <AppShell crumbs={[{ label: "Incidents" }]}>
        <IncidentList />
      </AppShell>
    </Protected>
  );
}
