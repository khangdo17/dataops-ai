import type { ReactNode } from "react";
import type { EvidenceBlock } from "@/lib/api";
import { label } from "@/lib/labels";

// Everything here may come from a model or from upstream data: text children only.

export function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="finding">
      <h3>{title}</h3>
      {children}
    </section>
  );
}

/** Evidence references. Following one opens the cited block. */
export function Refs({ prefix, ids }: { prefix: string; ids: string[] }) {
  if (!ids.length) return null;
  return (
    <span className="refs">
      {ids.map((id) => (
        <a
          key={id}
          className="cite"
          href={`#${prefix}-${id}`}
          aria-label={`Evidence ${id}`}
          onClick={() => {
            const block = document.getElementById(`${prefix}-${id}`)?.querySelector("details");
            if (block) block.open = true;
          }}
        >
          {id}
        </a>
      ))}
    </span>
  );
}

/** A rule-of-thumb level, deliberately never a percentage or a bar. */
export function Confidence({ level, note }: { level: string; note?: string }) {
  return (
    <span className="confidence">
      <span className="badge">Heuristic confidence: {level}</span>
      <span className="muted">{note ?? "not a probability"}</span>
    </span>
  );
}

export function EvidenceList({ prefix, blocks }: { prefix: string; blocks: EvidenceBlock[] }) {
  return (
    <ul className="evidence">
      {blocks.map((e) => (
        <li key={e.id} id={`${prefix}-${e.id}`}>
          <details>
            <summary>
              <span className="cite">{e.id}</span>
              <span>{e.type ? label(e.type) : "Evidence"}</span>
              {e.origin === "synthetic" && <span className="badge badge-sim">synthetic</span>}
            </summary>
            {e.text && <p className="evidence-text">{e.text}</p>}
            {e.source_ref && (
              <p className="muted">
                Source: {e.source_ref.table ?? "?"}:{e.source_ref.id ?? "?"}
              </p>
            )}
          </details>
        </li>
      ))}
    </ul>
  );
}
