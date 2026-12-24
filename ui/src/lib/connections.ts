"use client";

import { useSyncExternalStore } from "react";

import { api } from "./api";

// What the /connections routes return (src/quietpost/api/routes/connections.py).

export interface ConnectionTotals {
  made: number;
  refused: number;
  /** Made since midnight. */
  today: number;
}

export interface ConnectionEntry {
  id: number;
  at: string;
  host: string;
  port: number;
  /** "" when it isn't known. */
  address: string;
  place: "this-computer" | "local-network" | "internet" | "proxy" | "unknown";
  purpose: "model" | "mail" | "web-page" | "breach-list" | "https-check" | "traces" | "other";
  /** The proxy's host and port, or "". */
  proxy: string;
  allowed: boolean;
}

export interface Connections extends ConnectionTotals {
  first: string | null;
  last: string | null;
  /** The newest first. */
  entries: ConnectionEntry[];
  /** There are older ones. */
  more: boolean;
  /** The first entry that was changed or removed after it was written. */
  broken_at: number | null;
  file: string;
}

let totals: ConnectionTotals | null = null;
// Only the newest request may set them.
let latest = 0;
const listeners = new Set<() => void>();

/** Asks again: after a page change, and after something that can have connected. */
export function recheckConnections(): void {
  const mine = ++latest;
  api
    .connectionTotals()
    .catch(() => null)
    .then((next) => {
      if (mine === latest) {
        totals = next;
        listeners.forEach((listener) => listener());
      }
    });
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

/** The counts for the rail; null until they are known, and when they can't be read. */
export function useConnectionTotals(): ConnectionTotals | null {
  return useSyncExternalStore(
    subscribe,
    () => totals,
    () => null
  );
}
