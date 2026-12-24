"use client";

import Link from "next/link";
import { AccountPanel } from "@/components/AccountPanel";
import { NavBar } from "@/components/NavBar";
import { Protected } from "@/components/Protected";
import { SeverityBadge } from "@/components/SeverityBadge";
import { fetchIncidents, fetchOverview } from "@/lib/api";
import { fmtTime } from "@/lib/format";
import { useApi } from "@/lib/useApi";

function Stat({ label, value, href }: { label: string; value: number | string; href: string }) {
  return (
    <Link href={href} className="stat">
      <span className="stat-value">{value}</span>
      <span className="muted">{label}</span>
    </Link>
  );
}

function Overview() {
  const overview = useApi("overview", fetchOverview);
  const incidents = useApi("overview:incidents", () =>
    fetchIncidents({ limit: 10, openOnly: true }),
  );
  const pipelines = overview.data?.items;
  const count = (health: string) =>
    pipelines ? pipelines.filter((p) => p.observed_health === health).length : "…";
  const open = incidents.data?.items;

  return (
    <>
      <h1>Overview</h1>
      {(overview.error || incidents.error) && (
        <p role="alert" className="error">
          Could not load the overview.
        </p>
      )}
      <div className="stats">
        <Stat label="Healthy pipelines" value={count("healthy")} href="/pipelines" />
        <Stat label="Failed pipelines" value={count("failed")} href="/pipelines" />
        <Stat label="Unknown (not observable)" value={count("unknown")} href="/pipelines" />
        <Stat
          label="Open incidents (real pipelines)"
          value={
            pipelines ? pipelines.reduce((n, p) => n + (p.open_incident_count ?? 0), 0) : "…"
          }
          href="/incidents"
        />
      </div>
      <section className="card" aria-labelledby="recent-title">
        <h2 id="recent-title">Latest open incidents</h2>
        {incidents.loading && <p className="muted">Loading incidents…</p>}
        {open && open.length === 0 && <p className="muted">No open incidents.</p>}
        {open && open.length > 0 && (
          <div className="scroll">
            <table>
              <thead>
                <tr>
                  <th scope="col">Severity</th>
                  <th scope="col">Incident</th>
                  <th scope="col">Pipeline</th>
                  <th scope="col">State</th>
                  <th scope="col">Detected</th>
                </tr>
              </thead>
              <tbody>
                {open.map((i) => (
                  <tr key={i.id}>
                    <td>
                      <SeverityBadge severity={i.severity} />
                    </td>
                    <th scope="row">
                      <Link href={`/incidents/${encodeURIComponent(i.id)}`}>{i.type}</Link>
                    </th>
                    <td>
                      {i.pipeline_slug}
                      {i.is_simulated && <span className="badge badge-sim">Simulated</span>}
                    </td>
                    <td>{i.lifecycle_state}</td>
                    <td>{fmtTime(i.detected_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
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
