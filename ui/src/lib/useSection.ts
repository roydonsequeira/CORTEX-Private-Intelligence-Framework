"use client";

import { useCallback, useEffect, useState } from "react";

/** One part of a page, as it comes from its own route. */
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

const LOADING = { state: "loading" } as const;

/**
 * Loads a part of a page, and again whenever `stamp` changes: what was loaded for one
 * stamp is never shown for another. With no stamp there is nothing to ask for yet.
 * `load` has to be the same function on every render.
 */
export function useSection<T>(load: () => Promise<T>, stamp: string | null): Loaded<T> {
  const [held, setHeld] = useState<{ stamp: string | null; section: Section<T> }>({ stamp: null, section: LOADING });
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    if (stamp === null) {
      return;
    }
    let current = true;
    load()
      .then((data) => {
        if (current) setHeld({ stamp, section: { state: "ready", data } });
      })
      .catch((error: Error) => {
        // fetch throws a TypeError when nothing answers.
        const message =
          error instanceof TypeError
            ? "Quietpost isn't answering. Check that `quietpost serve` is still running."
            : error.message;
        if (current) setHeld({ stamp, section: { state: "failed", message } });
      });
    return () => {
      current = false;
    };
  }, [load, stamp, attempt]);

  const refresh = useCallback(() => setAttempt((n) => n + 1), []);
  const retry = useCallback(() => {
    setHeld((now) => ({ ...now, section: LOADING }));
    setAttempt((n) => n + 1);
  }, []);
  const change = useCallback((update: (data: T) => T) => {
    setHeld((now) =>
      now.section.state === "ready" ? { ...now, section: { state: "ready", data: update(now.section.data) } } : now
    );
  }, []);
  return { section: held.stamp === stamp ? held.section : LOADING, retry, refresh, change };
}
