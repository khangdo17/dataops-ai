"use client";

import { useRouter } from "next/navigation";
import { useEffect, type ReactNode } from "react";
import { Loading } from "@/components/ui";
import { useAuth } from "@/lib/auth";

/** Redirects to /login only when definitively unauthenticated (never when unavailable). */
export function Protected({ children }: { children: ReactNode }) {
  const { status, user } = useAuth();
  const router = useRouter();

  useEffect(() => {
    if (status === "unauthenticated") router.replace("/login");
  }, [status, router]);

  if (status !== "authenticated" || !user) {
    return (
      <main>
        <Loading>{status === "unavailable" ? "Waiting for the service…" : "Loading…"}</Loading>
      </main>
    );
  }
  return <>{children}</>;
}
