import { fmtSeconds, fmtTime } from "@/lib/format";

export interface TapeRun {
  id: string;
  started_at: string;
  ended_at?: string | null;
  normalized_status: string;
}

export function fmtSpan(ms: number): string {
  const min = Math.round(ms / 60000);
  if (min < 60) return `${min} min`;
  return min % 60 ? `${Math.floor(min / 60)} h ${min % 60} min` : `${min / 60} h`;
}

const iso = (t: number) => new Date(t).toISOString();

/**
 * Runs placed by when they started, so a missed schedule is visible as empty space.
 * After the last successful run the track is shaded neutral, and red only past the
 * freshness limit, measured as the detector measures it: from when that run ended.
 */
export function RunTape({
  runs,
  until,
  label,
  freshness,
}: {
  runs: TapeRun[];
  /** End of the time axis (snapshot time). */
  until?: string;
  /** Short caption, for example "Last 24 runs". */
  label?: string;
  /** `evaluated` is false when the pipeline could not be observed. */
  freshness?: { thresholdSeconds: number; evaluated: boolean };
}) {
  const times = runs.map((r) => Date.parse(r.started_at)).filter((t) => !Number.isNaN(t));
  if (times.length === 0) return <p className="muted">No runs recorded.</p>;
  const start = Math.min(...times);
  const end = Math.max(until ? Date.parse(until) : 0, ...times);
  const at = (t: number) => (end === start ? 100 : ((t - start) / (end - start)) * 100);
  const successes = runs
    .filter((r) => r.normalized_status === "succeeded")
    .map((r) => Date.parse(r.ended_at ?? r.started_at));
  const ref = until && successes.length ? Math.min(Math.max(...successes), end) : null;
  const limit = freshness?.thresholdSeconds;
  const breachAt = ref !== null && limit && freshness.evaluated ? ref + limit * 1000 : null;
  const breached = breachAt !== null && end > breachAt;

  let status: string | null = null;
  if (freshness && !freshness.evaluated) {
    status = "Freshness is not evaluated: the pipeline could not be observed.";
  } else if (ref !== null) {
    const since = `${fmtSpan(end - ref)} since the last successful run ended`;
    if (breachAt === null) status = `${since}.`;
    else if (breached) {
      status = `${since}. The ${fmtSeconds(limit)} freshness limit was passed at ${fmtTime(iso(breachAt))}.`;
    } else {
      status = `${since}, within the ${fmtSeconds(limit)} freshness limit (reached at ${fmtTime(iso(breachAt))}).`;
    }
  }

  return (
    <figure className="tape">
      <div className="tape-track" aria-hidden="true">
        {ref !== null && end > ref && (
          <span
            className="tape-wait"
            style={{ left: `${at(ref)}%`, width: `${at(breached ? breachAt : end) - at(ref)}%` }}
          >
            <em>No success for {fmtSpan(end - ref)}</em>
          </span>
        )}
        {breached && (
          <span className="tape-breach" style={{ left: `${at(breachAt)}%` }}>
            <em>Past freshness limit</em>
          </span>
        )}
        {runs.map((r) => (
          <span
            key={r.id}
            className={`tape-run tape-${r.normalized_status}`}
            title={`${fmtTime(r.started_at)} ${r.normalized_status}`}
            style={{ left: `clamp(3px, ${at(Date.parse(r.started_at))}%, 100% - 3px)` }}
          />
        ))}
      </div>
      <figcaption>
        <span>{fmtTime(iso(start))}</span>
        {label && <span>{label}</span>}
        <span>{fmtTime(iso(end))}</span>
      </figcaption>
      {status && <p className={breached ? "tape-status breach" : "tape-status"}>{status}</p>}
    </figure>
  );
}
