"use client";

import { FlaskConical, GitBranch, LayoutDashboard, MonitorPlay, TriangleAlert, Wrench } from "lucide-react";
import type { ReactNode } from "react";
import { AccountMenu } from "./AccountMenu";
import { Shell, type Crumb, type NavGroup, type NavItem } from "./Shell";

const icon = { size: 16, "aria-hidden": true } as const;

const GROUPS: NavGroup[] = [
  {
    items: [
      { href: "/overview", label: "Overview", icon: <LayoutDashboard {...icon} /> },
      { href: "/pipelines", label: "Pipelines", icon: <GitBranch {...icon} /> },
      { href: "/incidents", label: "Incidents", icon: <TriangleAlert {...icon} /> },
      { href: "/recovery", label: "Recovery", icon: <Wrench {...icon} /> },
      { href: "/simulation", label: "Simulation", icon: <FlaskConical {...icon} /> },
    ],
  },
];

const FOOTER: NavItem[] = [
  { href: "/demo", label: "Public demo", icon: <MonitorPlay {...icon} />, external: true },
];

/** The signed-in application frame: sidebar, breadcrumb bar and account menu. */
export function AppShell({ crumbs, children }: { crumbs: Crumb[]; children: ReactNode }) {
  return (
    <Shell groups={GROUPS} footer={FOOTER} crumbs={crumbs} account={<AccountMenu />}>
      {children}
    </Shell>
  );
}
