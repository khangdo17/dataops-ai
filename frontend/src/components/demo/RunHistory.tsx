import type { DemoRun } from "@/demo/data";
import { fmtDuration, fmtTime } from "@/lib/format";

export function RunHistory({ runs, caption }: { runs: DemoRun[]; caption: string }) {
  if (runs.length === 0) return <p className="muted">No runs recorded.</p>;
  return (
    <>
      <div className="strip" aria-hidden="true">
        {[...runs].reverse().map((r) => (
          <span key={r.id} className={`cell cell-${r.normalized_status}`} />
        ))}
      </div>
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
      </div>
    </>
  );
}
