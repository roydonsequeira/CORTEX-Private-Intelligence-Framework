"use client";

import { useSyncExternalStore } from "react";

import { FIELD, THEME_KEY } from "./themeScript";

/** "system" follows the computer's setting. */
export type Theme = "system" | "light" | "dark";

const listeners = new Set<() => void>();

/** The theme in use is the one on <html>, where THEME_SCRIPT and tokens.css look for it. */
function current(): Theme {
  const theme = document.documentElement.dataset.theme;
  return theme === "light" || theme === "dark" ? theme : "system";
}

function show(theme: Theme): void {
  const root = document.documentElement;
  // A change of theme is instant: the colours that fade under a pointer don't fade here.
  root.dataset.themeChanges = "";
  if (theme === "system") {
    delete root.dataset.theme;
  } else {
    root.dataset.theme = theme;
  }
  // The browser's bars on a phone take their colour from these, one for each system setting.
  for (const meta of document.querySelectorAll<HTMLMetaElement>('meta[name="theme-color"]')) {
    meta.content = FIELD[theme === "system" ? (meta.media.includes("dark") ? "dark" : "light") : theme];
  }
  void root.offsetWidth; // the new colours are worked out while nothing fades
  delete root.dataset.themeChanges;
  listeners.forEach((listener) => listener());
}

export function setTheme(theme: Theme): void {
  show(theme);
  try {
    if (theme === "system") {
      localStorage.removeItem(THEME_KEY);
    } else {
      localStorage.setItem(THEME_KEY, theme);
    }
  } catch {
    // A browser that keeps nothing: the choice holds until the page is loaded again.
  }
}

/** Another tab of Quietpost changed it. */
function onStorage(event: StorageEvent): void {
  if (event.key === THEME_KEY || event.key === null) {
    show(event.newValue === "light" || event.newValue === "dark" ? event.newValue : "system");
  }
}

function subscribe(listener: () => void): () => void {
  if (listeners.size === 0) {
    window.addEventListener("storage", onStorage);
  }
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
    if (listeners.size === 0) {
      window.removeEventListener("storage", onStorage);
    }
  };
}

export function useTheme(): Theme {
  return useSyncExternalStore(subscribe, current, () => "system");
}
