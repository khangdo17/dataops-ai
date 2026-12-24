"use client";

import Link from "next/link";
import { NavBar } from "@/components/NavBar";
import { Protected } from "@/components/Protected";
import { fetchAllRecoveryActions } from "@/lib/api";
import { fmtTime } from "@/lib/format";
import { useApi } from "@/lib/useApi";

function RecoveryList() {
  const { data, error, loading } = useApi("recovery", fetchAllRecoveryActions);
  return (
    <section className="card" aria-labelledby="rl-title">
      <h1 id="rl-title">Recovery</h1>
      <p className="muted">
        Recovery is advisory. Open an incident to propose, approve, execute or validate.
      </p>
      {loading && (
        <p role="status" className="muted">
          Loading recovery actions…
        </p>
      )}
      {error && (
        <p role="alert" className="error">
          Could not load recovery actions.
        </p>
      )}
      {data && data.length === 0 && <p className="muted">No recovery actions yet.</p>}
      {data && data.length > 0 && (
        <div className="scroll">
          <table>
            <thead>
              <tr>
                <th scope="col">Action</th>
                <th scope="col">Pipeline</th>
                <th scope="col">Status</th>
                <th scope="col">Validation</th>
                <th scope="col">Proposed</th>
              </tr>
            </thead>
            <tbody>
              {data.map((a) => (
                <tr key={a.id}>
                  <th scope="row">
                    <Link href={`/incidents/${encodeURIComponent(a.incident_id)}`}>
                      {a.action_type}
                    </Link>
                  </th>
                  <td>
                    {a.pipeline_slug}
                    {a.is_simulated && <span className="badge badge-sim">Simulated</span>}
                  </td>
                  <td>{a.status}</td>
                  <td>{a.validation_result ?? "—"}</td>
                  <td>{fmtTime(a.proposed_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

export default function RecoveryPage() {
  return (
    <Protected>
      <main className="wide">
        <NavBar />
        <RecoveryList />
      </main>
    </Protected>
  );
}
