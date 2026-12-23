"use client";

import { useCallback, useEffect, useState } from "react";

/** One part of the audit, as it comes from its own route. */
export type Section<T> =
  | { state: "loading" }
  | { state: "failed"; message: string }
  | { state: "ready"; data: T };

export interface Loaded<T> {
  section: Section<T>;
  /** Asks again, showing that it does. */
  retry: () => void;
  /** Asks again behind what is shown. */
  refresh: () => void;
  /** Changes what is shown without asking. */
  change: (update: (data: T) => T) => void;
}

/**
 * Loads a part of the audit, and again whenever `stamp` changes. `load` has to be
 * the same function on every render.
 */
export function useSection<T>(load: () => Promise<T>, stamp: string): Loaded<T> {
  const [section, setSection] = useState<Section<T>>({ state: "loading" });
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let current = true;
    load()
      .then((data) => {
        if (current) setSection({ state: "ready", data });
      })
      .catch((error: Error) => {
        // fetch throws a TypeError when nothing answers.
        const message =
          error instanceof TypeError
            ? "Quietpost isn't answering. Check that `quietpost serve` is still running."
            : error.message;
        if (current) setSection({ state: "failed", message });
      });
    return () => {
      current = false;
    };
  }, [load, stamp, attempt]);

  const refresh = useCallback(() => setAttempt((n) => n + 1), []);
  const retry = useCallback(() => {
    setSection({ state: "loading" });
    setAttempt((n) => n + 1);
  }, []);
  const change = useCallback((update: (data: T) => T) => {
    setSection((now) => (now.state === "ready" ? { state: "ready", data: update(now.data) } : now));
  }, []);
  return { section, retry, refresh, change };
}
