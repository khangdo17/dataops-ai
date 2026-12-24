"use client";

import Link from "next/link";
import { useState } from "react";
import { NavBar } from "@/components/NavBar";
import { Protected } from "@/components/Protected";
import { SeverityBadge } from "@/components/SeverityBadge";
import { fetchIncidents, isUnavailableError, type Incident } from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { fmtTime } from "@/lib/format";
import { useApi } from "@/lib/useApi";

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
  const first = useApi(`incidents:${openOnly}:${pipelineId ?? ""}`, () =>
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
    <section className="card" aria-labelledby="inc-title">
      <h1 id="inc-title">Incidents</h1>
      <div className="actions">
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
      {first.loading && (
        <p role="status" className="muted">
          Loading incidents…
        </p>
      )}
      {first.error && (
        <p role="alert" className="error">
          Could not load incidents.
        </p>
      )}
      {first.data && rows.length === 0 && <p className="muted">No incidents.</p>}
      {rows.length > 0 && (
        <table>
          <caption className="sr-only">Incidents</caption>
          <thead>
            <tr>
              <th scope="col">Severity</th>
              <th scope="col">Type</th>
              <th scope="col">Pipeline</th>
              <th scope="col">State</th>
              <th scope="col">Detected</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((i) => (
              <tr key={i.id}>
                <td>
                  <SeverityBadge severity={i.severity} />
                </td>
                <th scope="row">
                  <Link href={`/incidents/${encodeURIComponent(i.id)}`}>{i.type}</Link>
                </th>
                <td>
                  {i.pipeline_slug ?? "—"}
                  {i.is_simulated && <span className="badge badge-sim">Simulated</span>}
                </td>
                <td>
                  {i.lifecycle_state}
                  {i.status === "acknowledged" ? " (acknowledged)" : ""}
                </td>
                <td>{fmtTime(i.detected_at)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {moreError && (
        <p role="alert" className="error">
          Could not load more incidents.
        </p>
      )}
      {nextCursor && (
        <div className="actions">
          <button type="button" className="secondary" onClick={loadMore} disabled={busy}>
            {busy ? "Loading…" : "Load more"}
          </button>
        </div>
      )}
    </section>
  );
}

export default function IncidentsPage() {
  return (
    <Protected>
      <main className="wide">
        <NavBar />
        <IncidentList />
      </main>
    </Protected>
  );
}
