import { fmtTime } from "@/lib/format";

export interface TapeRun {
  id: string;
  started_at: string;
  normalized_status: string;
}

/**
 * Runs placed by when they actually started, so a missed schedule is visible as empty space.
 * Decorative for assistive technology: always render it beside a table or text with the same data.
 */
export function RunTape({
  runs,
  until,
  label,
}: {
  runs: TapeRun[];
  /** End of the time axis (snapshot time). The stretch after the last success is hatched. */
  until?: string;
  /** Short caption, for example "Last 24 runs". */
  label?: string;
}) {
  const times = runs.map((r) => Date.parse(r.started_at)).filter((t) => !Number.isNaN(t));
  if (times.length === 0) return <p className="muted">No runs recorded.</p>;
  const start = Math.min(...times);
  const end = Math.max(until ? Date.parse(until) : 0, ...times);
  const at = (t: number) => (end === start ? 100 : ((t - start) / (end - start)) * 100);
  const lastSuccess = Math.max(
    start,
    ...runs.filter((r) => r.normalized_status === "succeeded").map((r) => Date.parse(r.started_at)),
  );
  return (
    <figure className="tape">
      <div className="tape-track" aria-hidden="true">
        {until && at(lastSuccess) < 92 && (
          <span className="tape-gap" style={{ left: `${at(lastSuccess)}%` }} />
        )}
        {runs.map((r) => (
          <span
            key={r.id}
            className={`tape-run tape-${r.normalized_status}`}
            style={{ left: `max(0.45rem, ${at(Date.parse(r.started_at))}%)` }}
          />
        ))}
      </div>
      <figcaption>
        <span>{fmtTime(new Date(start).toISOString())}</span>
        {label && <span>{label}</span>}
        <span>{fmtTime(new Date(end).toISOString())}</span>
      </figcaption>
    </figure>
  );
}
