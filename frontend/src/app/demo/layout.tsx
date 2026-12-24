import type { Metadata } from "next";
import type { ReactNode } from "react";
import { DemoShell } from "@/components/demo/DemoShell";

export const metadata: Metadata = { title: "DataOps AI · public demo" };

export default function DemoLayout({ children }: { children: ReactNode }) {
  return <DemoShell>{children}</DemoShell>;
}
