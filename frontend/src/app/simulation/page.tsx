"use client";

import Link from "next/link";
import { useState } from "react";
import { NavBar } from "@/components/NavBar";
import { Protected } from "@/components/Protected";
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
      <section className="card" aria-labelledby="sim-title">
        <h1 id="sim-title">Failure simulation</h1>
        <p className="muted">
          Each run creates a separate synthetic pipeline and runs the real detection rules on it.
          Nothing touches a real pipeline or its data.
        </p>
        {message && (
          <p role="alert" className="error">
            {message}
          </p>
        )}
        {(catalogue.error || runs.error) && (
          <p role="alert" className="error">
            Could not load the simulation lab.
          </p>
        )}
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
                      disabled={busy}
                      onClick={() => run(() => startSimulation(s.key, template))}
                    >
                      Simulate {s.title.toLowerCase()}
                    </button>
                  )}
                </article>
              ))}
            </div>
          </>
        )}
      </section>
      <section className="card" aria-labelledby="runs-title">
        <h2 id="runs-title">Simulation runs</h2>
        {runs.data && runs.data.length === 0 && <p className="muted">No simulations yet.</p>}
        {runs.data && runs.data.length > 0 && (
          <div className="scroll">
            <table>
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
                          {r.scenario_key}
                        </Link>
                      ) : (
                        r.scenario_key
                      )}
                    </th>
                    <td>
                      <Link href={`/pipelines/${encodeURIComponent(r.pipeline_slug)}`}>
                        {r.pipeline_slug}
                      </Link>
                    </td>
                    <td>{fmtTime(r.started_at)}</td>
                    <td>{r.status}</td>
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
      </section>
    </>
  );
}

export default function SimulationPage() {
  return (
    <Protected>
      <main className="wide">
        <NavBar />
        <Lab />
      </main>
    </Protected>
  );
}
