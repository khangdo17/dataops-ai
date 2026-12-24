"use client";

import Link from "next/link";
import { useState } from "react";
import { AccountPanel } from "@/components/AccountPanel";
import { NavBar } from "@/components/NavBar";
import { HealthBadge } from "@/components/HealthBadge";
import { Protected } from "@/components/Protected";
import { Empty, ErrorNote, Loading, PageHeader, Panel } from "@/components/ui";
import { fetchOverview } from "@/lib/api";
import { fmtTime } from "@/lib/format";
import { useApi } from "@/lib/useApi";

function PipelineList() {
  const [attempt, setAttempt] = useState(0);
  const { data, error, loading } = useApi(attempt ? `overview:${attempt}` : "overview", fetchOverview);
  return (
    <>
      <PageHeader
        title="Pipelines"
        lede="Current health and latest run of each observed pipeline. Times are UTC."
      />
      <Panel label="Pipeline list">
        {loading && <Loading>Loading pipelines…</Loading>}
        {error && (
          <ErrorNote onRetry={() => setAttempt((n) => n + 1)}>Could not load pipelines.</ErrorNote>
        )}
        {data && data.items.length === 0 && <Empty>No pipelines registered.</Empty>}
        {data && data.items.length > 0 && (
          <div className="scroll">
            <table className="cards">
              <caption className="sr-only">Pipeline health overview</caption>
              <thead>
                <tr>
                  <th scope="col">Pipeline</th>
                  <th scope="col">Health</th>
                  <th scope="col">Open incidents</th>
                  <th scope="col">Latest run</th>
                  <th scope="col">Last synced</th>
                </tr>
              </thead>
              <tbody>
                {data.items.map((p) => (
                  <tr key={p.pipeline_id}>
                    <th scope="row">
                      <Link href={`/pipelines/${encodeURIComponent(p.slug)}`}>{p.display_name}</Link>
                    </th>
                    <td data-label="Health">
                      <HealthBadge health={p.observed_health} />
                      {p.is_breached === true && (
                        <span className="row-note breach">freshness breached</span>
                      )}
                    </td>
                    <td data-label="Open incidents">
                      <Link href={`/incidents?pipeline_id=${encodeURIComponent(p.pipeline_id)}`}>
                        {p.open_incident_count ?? 0}
                      </Link>
                    </td>
                    <td data-label="Latest run">
                      {p.latest_run_status ? (
                        <span className={`run-status run-status-${p.latest_run_status}`}>
                          {p.latest_run_status}
                        </span>
                      ) : (
                        "—"
                      )}
                    </td>
                    <td data-label="Last synced" className="nowrap">{fmtTime(p.last_synced_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Panel>
    </>
  );
}

export default function PipelinesPage() {
  return (
    <Protected>
      <main className="wide">
        <NavBar />
        <PipelineList />
        <AccountPanel />
      </main>
    </Protected>
  );
}
