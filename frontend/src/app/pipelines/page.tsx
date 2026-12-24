"use client";

import Link from "next/link";
import { AccountPanel } from "@/components/AccountPanel";
import { NavBar } from "@/components/NavBar";
import { HealthBadge } from "@/components/HealthBadge";
import { Protected } from "@/components/Protected";
import { fetchOverview } from "@/lib/api";
import { fmtTime } from "@/lib/format";
import { useApi } from "@/lib/useApi";

function Overview() {
  const { data, error, loading } = useApi("overview", fetchOverview);
  return (
    <section className="card" aria-labelledby="overview-title">
      <h1 id="overview-title">Pipelines</h1>
      {loading && (
        <p role="status" className="muted">
          Loading pipelines…
        </p>
      )}
      {error && (
        <p role="alert" className="error">
          Could not load pipelines.
        </p>
      )}
      {data && data.items.length === 0 && <p className="muted">No pipelines registered.</p>}
      {data && data.items.length > 0 && (
        <table>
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
                <td>
                  <HealthBadge health={p.observed_health} />
                  {p.is_breached === true && <span className="muted"> · freshness breached</span>}
                </td>
                <td>
                  <Link href={`/incidents?pipeline_id=${encodeURIComponent(p.pipeline_id)}`}>
                    {p.open_incident_count ?? 0}
                  </Link>
                </td>
                <td>{p.latest_run_status ?? "—"}</td>
                <td>{fmtTime(p.last_synced_at)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  );
}

export default function PipelinesPage() {
  return (
    <Protected>
      <main className="wide">
        <NavBar />
        <Overview />
        <AccountPanel />
      </main>
    </Protected>
  );
}
