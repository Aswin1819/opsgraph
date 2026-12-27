"use client";

import { useCallback, useEffect, useState } from "react";
import { clearSession, getAccessToken } from "./oidc";

// All requests go to the same origin (/api/...). next.config.ts rewrites them
// to the FastAPI backend, so the browser never makes a cross-origin call.
// Each request carries the signed-in user's access token; the API checks it.

/** Fired when the API says the token is missing or no longer valid (401). */
export const SIGNED_OUT_EVENT = "opsgraph:signed-out";

/** The signed-in user, as the API sees them (GET /api/me). */
export type Me = {
  id: string;
  name: string;
  roles: string[];
  permissions: ("browse" | "ask" | "screen" | "run_pipelines")[];
};

/** Error carrying the HTTP status, so callers can special-case e.g. 409. */
export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}

export async function apiFetch<T>(path: string, init?: RequestInit): Promise<T> {
  const token = getAccessToken();
  const res = await fetch(path, {
    ...init,
    headers: {
      "content-type": "application/json",
      ...(token ? { authorization: `Bearer ${token}` } : {}),
      ...Object.fromEntries(new Headers(init?.headers)),
    },
    cache: "no-store",
  });
  if (res.status === 401 && token) {
    clearSession(); // expired or revoked: show the sign-in screen
    window.dispatchEvent(new Event(SIGNED_OUT_EVENT));
  }
  if (!res.ok) {
    // FastAPI errors look like {"detail": "..."}; fall back to the raw text.
    const text = await res.text();
    let msg = text;
    try {
      msg = JSON.parse(text).detail ?? text;
    } catch {}
    throw new ApiError(
      res.status,
      `${res.status}: ${typeof msg === "string" ? msg : JSON.stringify(msg)}`,
    );
  }
  return res.json() as Promise<T>;
}

export function apiPost<T>(path: string, body: unknown): Promise<T> {
  return apiFetch<T>(path, { method: "POST", body: JSON.stringify(body) });
}

/**
 * Tiny data-fetching hook: GETs `path` whenever it changes.
 * Pass null to skip fetching. `reload()` re-fetches the same path.
 * Keeps the previous data while a new request is in flight (no table flicker).
 */
export function useApi<T>(path: string | null) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [tick, setTick] = useState(0);
  // `loading` is derived, not stored: a request is in flight while the key of the
  // last settled request differs from the current one (path + reload count).
  const key = path ? `${tick}:${path}` : null;
  const [settled, setSettled] = useState<string | null>(null);

  useEffect(() => {
    if (!path || !key) return;
    let cancelled = false; // ignore responses that arrive after path changed
    apiFetch<T>(path)
      .then((d) => {
        if (!cancelled) {
          setData(d);
          setError(null);
        }
      })
      .catch((e: Error) => !cancelled && setError(e.message))
      .finally(() => !cancelled && setSettled(key));
    return () => {
      cancelled = true;
    };
  }, [path, key]);

  const reload = useCallback(() => setTick((t) => t + 1), []);
  const loading = key !== null && settled !== key;
  return { data, error, loading, reload };
}
