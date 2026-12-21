"use client";

import { useAuth } from "@/lib/auth";

export const WAKING_TEXT = "Waking the service (free-tier cold start, up to ~1 minute)…";

export function ServiceBanner() {
  const { service, retryWake } = useAuth();
  if (service === "ok") return null;
  if (service === "waking") {
    return (
      <div role="status" className="banner banner-waking">
        {WAKING_TEXT}
      </div>
    );
  }
  return (
    <div role="alert" className="banner banner-gaveup">
      <span>The service did not respond in time. It may still be starting.</span>
      <button type="button" onClick={retryWake}>
        Retry
      </button>
    </div>
  );
}
