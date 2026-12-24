import { RunTape } from "@/components/ui";
import type { DemoRun } from "@/demo/data";
import type { Freshness } from "@/lib/api";
import { fmtDuration, fmtTime } from "@/lib/format";

/** "8 succeeded, 3 partial": the tape in words, counted from the recorded runs. */
function summary(runs: DemoRun[]): string {
  const counts = new Map<string, number>();
  for (const r of runs) counts.set(r.normalized_status, (counts.get(r.normalized_status) ?? 0) + 1);
  return [...counts].map(([status, n]) => `${n} ${status}`).join(", ");
}

export function RunHistory({
  runs,
  caption,
  until,
  freshness,
}: {
  runs: DemoRun[];
  caption: string;
  /** Snapshot time that ends the tape's axis. */
  until: string;
  freshness: Freshness;
}) {
  if (runs.length === 0) return <p className="muted">No runs recorded.</p>;
  // a run with no start time has no place on the axis; the table still lists it
  const placed = runs.flatMap((r) => (r.started_at ? [{ ...r, started_at: r.started_at }] : []));
  return (
    <>
      <RunTape
        runs={placed}
        until={until}
        label="Up to detection"
        freshness={{
          thresholdSeconds: freshness.freshness_threshold_seconds,
          evaluated: freshness.is_breached !== null,
        }}
      />
      <p className="tape-summary">
        {runs.length} recorded runs: {summary(runs)}.
      </p>
      <details className="runs">
        <summary>Run details</summary>
        <div className="scroll">
          <table>
            <caption className="sr-only">{caption}</caption>
            <thead>
              <tr>
                <th scope="col">Started</th>
                <th scope="col">Status</th>
                <th scope="col">Duration</th>
                <th scope="col">Sources</th>
              </tr>
            </thead>
            <tbody>
              {runs.slice(0, 6).map((r) => (
                <tr key={r.id}>
                  <td>{fmtTime(r.started_at)}</td>
                  <td>{r.normalized_status}</td>
                  <td>{fmtDuration(r.duration_ms)}</td>
                  <td>
                    {Object.entries(r.sources)
                      .map(([k, v]) => `${k}: ${v}`)
                      .join(", ")}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {runs.length > 6 && <p className="muted">Showing the newest 6.</p>}
        </div>
      </details>
    </>
  );
}

/** Text key for the tape colours and hatching. */
export function TapeKey() {
  return (
    <ul className="tape-key" aria-label="Run tape key">
      {["succeeded", "partial", "failed", "stuck", "unknown"].map((s) => (
        <li key={s}>
          <span className={`swatch tape-${s}`} aria-hidden="true" />
          {s}
        </li>
      ))}
      <li>
        <span className="swatch swatch-wait" aria-hidden="true" />
        waiting for a success
      </li>
      <li>
        <span className="swatch swatch-gap" aria-hidden="true" />
        past freshness limit
      </li>
    </ul>
  );
}
