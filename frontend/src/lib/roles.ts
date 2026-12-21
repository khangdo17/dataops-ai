import type { Operator, Role } from "./api";

/**
 * DISPLAY-ONLY gating. These helpers decide what the UI shows; they are not a
 * security control. The server re-checks role and scope on every request
 * (api/auth/security.py) and never trusts anything the client claims.
 */
const RANK: Record<Role, number> = { viewer: 0, operator: 1, admin: 2 };

export function hasRole(user: Operator | null, min: Role): boolean {
  return !!user && RANK[user.role] >= RANK[min];
}

/** Mirrors the server rule: admin role AND the per-account flag. */
export function canExecuteRecovery(user: Operator | null): boolean {
  return !!user && user.role === "admin" && user.recovery_execute_scope;
}
