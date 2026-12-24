"use client";

import Link from "next/link";
import { useState } from "react";
import { Protected } from "@/components/Protected";
import { AppShell } from "@/components/shell/AppShell";
import { ErrorNote, Loading, PageHeader, Panel, SimTag } from "@/components/ui";
import {
  ApiError,
  cleanupSimulation,
  fetchScenarios,
  fetchSimulationRuns,
  isUnavailableError,
  startSimulation,
} from "@/lib/api";
import { useAuth } from "@/lib/auth";
import { fmtTime } from "@/lib/format";
import { label } from "@/lib/labels";
import { hasRole } from "@/lib/roles";
import { useApi } from "@/lib/useApi";

function Lab() {
  const { user, reportUnavailable } = useAuth();
  const [version, setVersion] = useState(0);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [template, setTemplate] = useState("air_quality");
  const catalogue = useApi("scenarios", fetchScenarios);
  const runs = useApi(`simulations:${version}`, fetchSimulationRuns);
  const operator = hasRole(user, "operator");

  async function run(fn: () => Promise<unknown>) {
    setBusy(true);
    setMessage(null);
    try {
      await fn();
    } catch (e) {
      if (isUnavailableError(e)) reportUnavailable();
      setMessage(e instanceof ApiError ? e.message : "The request failed.");
    } finally {
      setVersion((v) => v + 1);
      setBusy(false);
    }
  }

  return (
    <>
      <PageHeader
        title="Failure simulation"
        lede="Each run creates a separate synthetic pipeline and runs the real detection rules on it. Nothing touches a real pipeline or its data."
      />
      {message && <ErrorNote>{message}</ErrorNote>}
      {(catalogue.error || runs.error) && (
        <ErrorNote>Could not load the simulation lab. Reload the page to try again.</ErrorNote>
      )}
      <Panel title="Scenarios" aside={<SimTag />}>
        {catalogue.loading && <Loading>Loading scenarios…</Loading>}
        {!operator && <p className="muted">Starting a simulation needs the operator role.</p>}
        {catalogue.data && (
          <>
            <label>
              Pipeline to imitate
              <select value={template} onChange={(e) => setTemplate(e.target.value)}>
                {catalogue.data.pipeline_templates.map((t) => (
                  <option key={t.key} value={t.key}>
                    {t.display_name}
                  </option>
                ))}
              </select>
            </label>
            <div className="grid">
              {catalogue.data.scenarios.map((s) => (
                <article key={s.key} className="tile">
                  <h3>{s.title}</h3>
                  <p className="muted">{s.description}</p>
                  {operator && (
                    <button
                      type="button"
                      className="secondary"
                      disabled={busy}
                      onClick={() => run(() => startSimulation(s.key, template))}
                    >
                      Simulate {s.title.charAt(0).toLowerCase() + s.title.slice(1)}
                    </button>
                  )}
                </article>
              ))}
            </div>
          </>
        )}
      </Panel>
      <Panel title="Simulation runs" label="Simulation runs">
        {runs.loading && <Loading>Loading simulation runs…</Loading>}
        {runs.data && runs.data.length === 0 && <p className="muted">No simulations yet.</p>}
        {runs.data && runs.data.length > 0 && (
          <div className="scroll">
            <table className="cards">
              <thead>
                <tr>
                  <th scope="col">Scenario</th>
                  <th scope="col">Synthetic pipeline</th>
                  <th scope="col">Started</th>
                  <th scope="col">Status</th>
                  <th scope="col">
                    <span className="sr-only">Actions</span>
                  </th>
                </tr>
              </thead>
              <tbody>
                {runs.data.map((r) => (
                  <tr key={r.id}>
                    <th scope="row">
                      {r.resulting_incident_id ? (
                        <Link href={`/incidents/${encodeURIComponent(r.resulting_incident_id)}`}>
                          {label(r.scenario_key)}
                        </Link>
                      ) : (
                        label(r.scenario_key)
                      )}
                    </th>
                    <td data-label="Pipeline">
                      <Link href={`/pipelines/${encodeURIComponent(r.pipeline_slug)}`}>
                        {r.pipeline_slug}
                      </Link>
                    </td>
                    <td data-label="Started">{fmtTime(r.started_at)}</td>
                    <td data-label="Status">{label(r.status)}</td>
                    <td>
                      {operator && r.status === "completed" && (
                        <button
                          type="button"
                          className="secondary"
                          disabled={busy}
                          onClick={() => run(() => cleanupSimulation(r.id))}
                        >
                          Clean up
                        </button>
                      )}
                    </td>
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

export default function SimulationPage() {
  return (
    <Protected>
      <AppShell crumbs={[{ label: "Simulation" }]}>
        <Lab />
      </AppShell>
    </Protected>
  );
}
