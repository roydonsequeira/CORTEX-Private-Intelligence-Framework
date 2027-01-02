"use client";

import { useId } from "react";

import { setTheme, useTheme, type Theme } from "@/lib/theme";

const CHOICES: { theme: Theme; label: string; inFull?: string }[] = [
  { theme: "light", label: "Light" },
  { theme: "dark", label: "Dark" },
  { theme: "system", label: "Auto", inFull: "Auto, the same as this computer" }
];

/** Light, dark, or whatever the computer is set to. The browser keeps the choice. */
export function ThemeChoice() {
  const theme = useTheme();
  // The rail and the menu each have one, and radio buttons are grouped by name.
  const name = useId();
  return (
    <fieldset className="themes">
      <legend className="model-line-label">Appearance</legend>
      <div className="themes-row">
        {CHOICES.map((choice) => (
          <label key={choice.theme} className="theme" title={choice.inFull}>
            <input
              type="radio"
              className="sr-only"
              name={name}
              value={choice.theme}
              aria-label={choice.inFull}
              checked={theme === choice.theme}
              onChange={() => setTheme(choice.theme)}
            />
            {choice.label}
          </label>
        ))}
      </div>
    </fieldset>
  );
}
