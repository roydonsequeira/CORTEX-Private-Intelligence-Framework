import type { ReactNode } from "react";

import { ErrorIcon, InfoIcon, PlugIcon } from "./icons";

const TONE_ICON = { info: InfoIcon, error: ErrorIcon, "no-model": PlugIcon } as const;

type NoticeProps = {
  /** info: why a section is empty. error: what failed. no-model: what a model would add. */
  tone?: keyof typeof TONE_ICON;
  /** What happened or why it's empty, and what to do. */
  children: ReactNode;
  /** The ways forward, as buttons. */
  actions?: ReactNode;
  /** "status" when the notice appears after the page has loaded. */
  role?: "status" | "alert";
};

/** The empty, error and no-model state inside a section. */
export function Notice({ tone = "info", children, actions, role }: NoticeProps) {
  const Icon = TONE_ICON[tone];
  return (
    <div className="notice" data-tone={tone} role={role}>
      <Icon />
      <div className="notice-text">{children}</div>
      {actions ? <div className="notice-actions">{actions}</div> : null}
    </div>
  );
}
