"use client";

import { useEffect, useRef, useState } from "react";
import { isUnavailableError } from "./api";
import { useAuth } from "./auth";

export interface ApiState<T> {
  data: T | null;
  error: Error | null;
  /** True while loading, including while waiting for a cold service to wake. */
  loading: boolean;
}

interface Settled<T> {
  tag: string;
  data: T | null;
  error: Error | null;
}

/**
 * Fetch on mount / when `key` changes / when the service recovers from a cold start.
 * An "unavailable" failure starts the wake loop (banner) and keeps `loading` true;
 * the fetch is retried automatically on recovery (epoch bump). Any other error is surfaced.
 */
export function useApi<T>(key: string, fn: () => Promise<T>, enabled = true): ApiState<T> {
  const { epoch, reportUnavailable } = useAuth();
  const tag = `${key}|${epoch}`;
  const [settled, setSettled] = useState<Settled<T> | null>(null);
  const fnRef = useRef(fn);
  useEffect(() => {
    fnRef.current = fn;
  });

  useEffect(() => {
    if (!enabled) return;
    let cancelled = false;
    fnRef.current().then(
      (data) => {
        if (!cancelled) setSettled({ tag, data, error: null });
      },
      (error: unknown) => {
        if (cancelled) return;
        if (isUnavailableError(error)) {
          reportUnavailable();
          return; // stay loading; the epoch bump re-runs this effect
        }
        setSettled({
          tag,
          data: null,
          error: error instanceof Error ? error : new Error("Request failed"),
        });
      },
    );
    return () => {
      cancelled = true;
    };
  }, [tag, enabled, reportUnavailable]);

  if (!settled || settled.tag !== tag) return { data: null, error: null, loading: true };
  return { data: settled.data, error: settled.error, loading: false };
}
