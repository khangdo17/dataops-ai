import Link from "next/link";
import { SeverityBadge } from "@/components/SeverityBadge";
import { SimTag } from "@/components/ui";
import type { Incident } from "@/lib/api";
import { fmtTime } from "@/lib/format";
import { label } from "@/lib/labels";

/** The one incident table, shared by the overview and the incident list. */
export function IncidentTable({ rows, caption }: { rows: Incident[]; caption: string }) {
  return (
    <div className="scroll">
      <table className="incident-table cards">
        <caption className="sr-only">{caption}</caption>
        <thead>
          <tr>
            <th scope="col">Severity</th>
            <th scope="col">Type</th>
            <th scope="col">Pipeline</th>
            <th scope="col">State</th>
            <th scope="col">Detected</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((i) => (
            <tr key={i.id}>
              <td>
                <SeverityBadge severity={i.severity} />
              </td>
              <th scope="row">
                <Link href={`/incidents/${encodeURIComponent(i.id)}`} title={i.type}>
                  {label(i.type)}
                </Link>
                <span className="row-note">{i.summary}</span>
              </th>
              <td>
                {i.pipeline_slug ?? "—"}
                {i.is_simulated && (
                  <span className="row-tag">
                    <SimTag />
                  </span>
                )}
              </td>
              <td>
                <span title={i.lifecycle_state}>{label(i.lifecycle_state)}</span>
                {i.status === "acknowledged" ? " (acknowledged)" : ""}
              </td>
              <td className="nowrap">{fmtTime(i.detected_at)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
