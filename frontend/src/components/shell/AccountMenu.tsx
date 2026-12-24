"use client";

import * as Popover from "@radix-ui/react-popover";
import { LogOut, RefreshCw } from "lucide-react";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { useAuth } from "@/lib/auth";
import { canExecuteRecovery } from "@/lib/roles";

export function AccountMenu() {
  const { user, logout, refresh } = useAuth();
  const router = useRouter();
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  if (!user) return null;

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
    <Popover.Root onOpenChange={() => setNote(null)}>
      <Popover.Trigger asChild>
        <button type="button" className="ghost" aria-label="Account menu">
          <span className="avatar" aria-hidden="true">
            {user.email.slice(0, 1)}
          </span>
        </button>
      </Popover.Trigger>
      <Popover.Portal>
        <Popover.Content className="popover" align="end" sideOffset={6} aria-label="Account">
          <dl>
            <dt>Email</dt>
            <dd>{user.email}</dd>
            <dt>Role</dt>
            <dd>{user.role}</dd>
            <dt>Recovery execute scope</dt>
            <dd>{user.recovery_execute_scope ? "yes" : "no"}</dd>
            <dt>ID</dt>
            <dd>{user.id}</dd>
          </dl>
          {/* Display-only gating; the server re-checks every request. */}
          <p className="muted">
            {canExecuteRecovery(user)
              ? "You may execute approved recovery actions."
              : "Executing recovery needs an admin with the recovery:execute scope."}
          </p>
          <div className="actions">
            <button type="button" className="secondary" onClick={onRefresh} disabled={busy}>
              <RefreshCw size={14} aria-hidden="true" />
              Refresh session
            </button>
            <button type="button" className="secondary" onClick={onLogout} disabled={busy}>
              <LogOut size={14} aria-hidden="true" />
              Log out
            </button>
          </div>
          {note && (
            <p role="status" className="muted">
              {note}
            </p>
          )}
        </Popover.Content>
      </Popover.Portal>
    </Popover.Root>
  );
}
