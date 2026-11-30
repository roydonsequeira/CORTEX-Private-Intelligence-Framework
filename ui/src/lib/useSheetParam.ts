"use client";

import { useSearchParams } from "next/navigation";
import { useCallback, useState } from "react";

// Marks the history entries a sheet added, so Close can step back over them.
const MARK = "quietpostSheet";

/**
 * Opens a sheet by putting what it shows in the URL (?<param>=<id>), so that
 * the browser's Back button closes it and a link can point at it. Opening
 * another item from an open sheet replaces the entry instead of adding one, so
 * Back always returns to the page.
 */
export function openSheet(param: string, id: string): void {
  const url = new URL(window.location.href);
  const alreadyOpen = url.searchParams.has(param);
  url.searchParams.set(param, id);
  // Only the mark goes into the history entry. Next.js copies its router state
  // in itself, and it ignores (doesn't sync) a call whose data already carries
  // that state.
  if (alreadyOpen) {
    window.history.replaceState({ [MARK]: window.history.state?.[MARK] === true }, "", url);
  } else {
    window.history.pushState({ [MARK]: true }, "", url);
  }
}

/** Closes the sheet: back over the entry it added, or out of a link that opened it. */
export function closeSheet(param: string): void {
  if (window.history.state?.[MARK] === true) {
    window.history.back();
    return;
  }
  const url = new URL(window.location.href);
  url.searchParams.delete(param);
  window.history.replaceState({}, "", url);
}

/**
 * What the sheet for `param` shows, read from the URL. The component calling
 * this needs a <Suspense> boundary above it, because the static export can't
 * know the query string ahead of time.
 */
export function useSheetParam(param: string) {
  const value = useSearchParams().get(param);
  const [instant, setInstant] = useState(false);

  const open = useCallback(
    (id: string, options: { instant?: boolean } = {}) => {
      setInstant(Boolean(options.instant));
      openSheet(param, id);
    },
    [param]
  );
  const close = useCallback(() => closeSheet(param), [param]);

  return { value, instant, open, close };
}

/** The source email shown in the sheet: ?source=<message id>. */
export function useSourceParam() {
  const { value, ...rest } = useSheetParam("source");
  return { source: value, ...rest };
}
