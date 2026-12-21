"use client";

import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { useAuth } from "@/lib/auth";
import { canExecuteRecovery, hasRole } from "@/lib/roles";

export default function HomePage() {
  const { status, user, logout, refresh } = useAuth();
  const router = useRouter();
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<string | null>(null);

  useEffect(() => {
    if (status === "unauthenticated") router.replace("/login");
  }, [status, router]);

  if (status !== "authenticated" || !user) {
    return (
      <main>
        <p role="status" className="muted">
          Loading…
        </p>
      </main>
    );
  }

  async function onRefresh() {
    setBusy(true);
    setNote(null);
    try {
      await refresh();
      setNote("Session refreshed.");
    } catch {
      setNote("Could not refresh the session.");
    } finally {
      setBusy(false);
    }
  }

  async function onLogout() {
    setBusy(true);
    await logout();
    router.replace("/login");
  }

  return (
    <main>
      <section className="card" aria-labelledby="home-title">
        <h1 id="home-title">DataOps AI</h1>
        <p className="muted">Signed-in operator (from /auth/me)</p>
        <dl>
          <dt>ID</dt>
          <dd>{user.id}</dd>
          <dt>Email</dt>
          <dd>{user.email}</dd>
          <dt>Role</dt>
          <dd>{user.role}</dd>
          <dt>Recovery execute scope</dt>
          <dd>{user.recovery_execute_scope ? "yes" : "no"}</dd>
        </dl>
        {/* Display-only gating; the server re-checks every request. */}
        {hasRole(user, "operator") && (
          <p className="muted">Operator tools will appear here in a later phase.</p>
        )}
        {canExecuteRecovery(user) && (
          <p className="muted">You may execute approved recovery actions (later phase).</p>
        )}
        <div className="actions">
          <button type="button" className="secondary" onClick={onRefresh} disabled={busy}>
            Refresh session
          </button>
          <button type="button" onClick={onLogout} disabled={busy}>
            Log out
          </button>
        </div>
        {note && (
          <p role="status" className="muted">
            {note}
          </p>
        )}
      </section>
    </main>
  );
}
