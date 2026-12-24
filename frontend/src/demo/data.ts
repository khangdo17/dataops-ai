/**
 * Recorded public-demo data (tools/demo/export_demo.py). Synthetic only; bundled at build time,
 * so the demo makes no request to the backend, the database or any model.
 */
import type {
  AuditEvent,
  Freshness,
  Incident,
  IncidentEvent,
  Investigation,
  RecoveryAction,
  Recommendations,
  RunSummary,
} from "@/lib/api";
import data from "./data.json";

export interface DemoRun extends RunSummary {
  sources: Record<string, string>;
}

export interface Scenario {
  key: string;
  title: string;
  description: string;
  pipeline: "air_quality" | "market_pulse";
  action_type: string;
  schedule_seconds: number;
  freshness: Freshness;
  runs: DemoRun[];
  incident: Incident;
  investigation: Investigation;
  recommendations: Recommendations;
  action: RecoveryAction;
  final_state: string;
  timeline: IncidentEvent[];
  audit: AuditEvent[];
}

export const SCENARIOS = data.scenarios as unknown as Scenario[];

export const PIPELINE_NAMES = {
  air_quality: "Air Quality Monitoring Platform",
  market_pulse: "Vietnam Market Pulse",
} as const;
