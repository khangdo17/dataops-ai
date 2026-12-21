/**
 * Cold-start wake loop (ADR 0006): poll /healthz with exponential backoff until the
 * service answers or the budget runs out. Pure with respect to time/IO so it is testable.
 */
export const WAKE_MAX_MS = 120_000;
export const WAKE_FIRST_DELAY_MS = 1_000;
export const WAKE_MAX_DELAY_MS = 10_000;

export interface WakeDeps {
  ping: () => Promise<boolean>;
  sleep: (ms: number) => Promise<void>;
  now: () => number;
  /** Return true to abandon the loop (unmount / superseded). */
  shouldStop?: () => boolean;
  maxMs?: number;
}

/** Resolves true when the service became healthy, false on timeout or abandonment. */
export async function waitForService(deps: WakeDeps): Promise<boolean> {
  const maxMs = deps.maxMs ?? WAKE_MAX_MS;
  const start = deps.now();
  let delay = WAKE_FIRST_DELAY_MS;
  for (;;) {
    if (deps.shouldStop?.()) return false;
    if (await deps.ping()) return true;
    if (deps.shouldStop?.()) return false;
    if (deps.now() - start + delay > maxMs) return false;
    await deps.sleep(delay);
    delay = Math.min(delay * 2, WAKE_MAX_DELAY_MS);
  }
}
