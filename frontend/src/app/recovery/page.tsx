"use client";

import Link from "next/link";
import { NavBar } from "@/components/NavBar";
import { Protected } from "@/components/Protected";
import { Empty, ErrorNote, Loading, PageHeader, Panel, SimTag } from "@/components/ui";
import { fetchAllRecoveryActions } from "@/lib/api";
import { fmtTime } from "@/lib/format";
import { useApi } from "@/lib/useApi";

function RecoveryList() {
  const { data, error, loading } = useApi("recovery", fetchAllRecoveryActions);
  return (
    <>
      <PageHeader
        title="Recovery"
        lede="Recovery is advisory. Open an incident to propose, approve, execute or validate."
      />
      {loading && <Loading>Loading recovery actions…</Loading>}
      {error && <ErrorNote>Could not load recovery actions. Reload the page to try again.</ErrorNote>}
      {data && data.length === 0 && (
        <Panel>
          <Empty>
            No recovery actions yet. Propose one from an <Link href="/incidents">incident</Link>.
          </Empty>
        </Panel>
      )}
      {data && data.length > 0 && (
        <Panel label="Recovery actions">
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
                    {a.is_simulated && <SimTag />}
                  </td>
                  <td>{a.status}</td>
                  <td>{a.validation_result ?? "—"}</td>
                  <td>{fmtTime(a.proposed_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        </Panel>
      )}
    </>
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
