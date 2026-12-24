import type { Metadata } from "next";
import type { ReactNode } from "react";

export const metadata: Metadata = { title: "DataOps AI · public demo" };

export default function DemoLayout({ children }: { children: ReactNode }) {
  return (
    <>
      <header className="topnav-demo">
        <a className="brand" href="/demo">
          DataOps AI
        </a>
        <a href="https://github.com/khangdo17/dataops-ai">Source code</a>
        <a href="/login">Operator sign-in</a>
      </header>
      <p className="notice" role="note">
        Recorded demo. All pipelines, runs and incidents are <strong>simulated</strong>. Nothing
        here calls a language model, a real pipeline or a database.
      </p>
      <main className="wide">{children}</main>
    </>
  );
}
