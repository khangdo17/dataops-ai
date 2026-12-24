"use client";

import { Clock3, Code2, FileWarning, LayoutDashboard, LogIn, OctagonX, Timer, TriangleAlert, Unplug } from "lucide-react";
import { usePathname } from "next/navigation";
import type { ReactNode } from "react";
import { Shell, type NavGroup, type NavItem } from "@/components/shell/Shell";
import { SCENARIOS } from "@/demo/data";

const icon = { size: 16, "aria-hidden": true } as const;

const SCENARIO_ICONS: Record<string, ReactNode> = {
  pipeline_failure: <OctagonX {...icon} />,
  stuck_job: <Timer {...icon} />,
  partial_failure_streak: <TriangleAlert {...icon} />,
  freshness_sla_breach: <Clock3 {...icon} />,
  schema_drift: <FileWarning {...icon} />,
  connector_unavailable: <Unplug {...icon} />,
};

const GROUPS: NavGroup[] = [
  { items: [{ href: "/demo", label: "Overview", icon: <LayoutDashboard {...icon} /> }] },
  {
    label: "Failure scenarios",
    items: SCENARIOS.map((s) => ({
      href: `/demo/scenarios/${s.key}`,
      label: s.title,
      icon: SCENARIO_ICONS[s.key] ?? <TriangleAlert {...icon} />,
    })),
  },
];

const FOOTER: NavItem[] = [
  { href: "https://github.com/khangdo17/dataops-ai", label: "Source code", icon: <Code2 {...icon} />, external: true },
  { href: "/login", label: "Operator sign-in", icon: <LogIn {...icon} />, external: true },
];

/** The public demo's frame. It has no auth and makes no request. */
export function DemoShell({ children }: { children: ReactNode }) {
  const path = usePathname();
  const scenario = SCENARIOS.find((s) => path === `/demo/scenarios/${s.key}`);
  return (
    <Shell
      groups={GROUPS}
      footer={FOOTER}
      crumbs={scenario ? [{ label: "Demo", href: "/demo" }, { label: scenario.title }] : [{ label: "Demo" }]}
      account={<span className="badge badge-sim">Recorded demo</span>}
    >
      <p className="disclosure" role="note">
        All pipelines, runs and incidents here are <strong>simulated</strong>. Results were recorded
        in advance: nothing calls a language model, a real pipeline or a database.
      </p>
      {children}
    </Shell>
  );
}
