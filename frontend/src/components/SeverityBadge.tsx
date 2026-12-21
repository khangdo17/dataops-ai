const GLYPH: Record<string, string> = { critical: "▲", warning: "!", info: "i" };

/** Severity is conveyed by glyph and text, never colour alone. */
export function SeverityBadge({ severity }: { severity: string }) {
  return (
    <span className={`badge badge-sev-${severity}`} data-severity={severity}>
      <span aria-hidden="true">{GLYPH[severity] ?? "?"}</span> {severity}
    </span>
  );
}
