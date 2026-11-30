"use client";

import { useSearchParams } from "next/navigation";
import { useCallback, useState } from "react";

const PARAM = "source";
// Marks the history entries this hook added, so Close can step back over them.
const MARK = "quietpostSource";

/**
 * The source email shown in the sheet, kept in the URL (?source=<message id>)
 * so that the browser's Back button closes the sheet and a link can point at
 * it. Opening another source from an open sheet replaces the entry instead of
 * adding one, so Back always returns to the page.
 *
 * The page calling this needs a <Suspense> boundary around it, because the
 * static export can't know the query string ahead of time.
 */
export function useSourceParam() {
  const params = useSearchParams();
  const source = params.get(PARAM);
  const [instant, setInstant] = useState(false);

  // Only this hook's own mark goes into the history entry. Next.js copies its
  // router state in itself, and it ignores (doesn't sync) a call whose data
  // already carries that state.
  const open = useCallback((id: string, options: { instant?: boolean } = {}) => {
    setInstant(Boolean(options.instant));
    const url = new URL(window.location.href);
    const alreadyOpen = url.searchParams.has(PARAM);
    url.searchParams.set(PARAM, id);
    if (alreadyOpen) {
      window.history.replaceState({ [MARK]: window.history.state?.[MARK] === true }, "", url);
    } else {
      window.history.pushState({ [MARK]: true }, "", url);
    }
  }, []);

  const close = useCallback(() => {
    if (window.history.state?.[MARK] === true) {
      window.history.back();
      return;
    }
    const url = new URL(window.location.href);
    url.searchParams.delete(PARAM);
    window.history.replaceState({}, "", url);
  }, []);

  return { source, instant, open, close };
}
