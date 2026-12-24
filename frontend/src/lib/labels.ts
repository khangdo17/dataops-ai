/** Readable names for the API's identifiers. Display only: values sent back stay raw. */
const LABELS: Record<string, string> = {
  run_failed: "Pipeline failure",
  run_stuck: "Stuck run",
  run_partial_streak: "Repeated partial runs",
  freshness_sla_breach: "Freshness SLA breach",
  schema_drift: "Schema drift",
  connector_unavailable: "Connector unavailable",
  partial_failure_streak: "Partial failure",
  pipeline_failure: "Pipeline failure",
  stuck_run: "Stuck pipeline run",
  closed_no_action: "Closed with no action",
  advisory_retry: "Advisory retry",
  force_finalize_stuck_run: "Force-finalize stuck run",
  acknowledge_and_monitor: "Acknowledge and monitor",
  ai_agent: "Investigator",
  human: "Operator",
  system: "System",
};

export function label(value: string): string {
  if (LABELS[value]) return LABELS[value];
  const words = value.replace(/_/g, " ");
  return words.charAt(0).toUpperCase() + words.slice(1);
}

/** "human:<uuid>" reads as "Operator"; the full actor belongs in a title or details. */
export function actorLabel(actor: string): string {
  return label(actor.split(":")[0] ?? actor);
}

/** Timestamps in evidence are shortened for reading; anything else is returned as given. */
export function isIsoTime(value: unknown): value is string {
  return typeof value === "string" && /^\d{4}-\d\d-\d\dT\d\d:\d\d/.test(value);
}
