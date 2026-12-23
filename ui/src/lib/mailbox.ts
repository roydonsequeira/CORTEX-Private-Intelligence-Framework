"use client";

import { useSyncExternalStore } from "react";

import { api } from "./api";
import type { Mailbox } from "./mail";

/** What the rail and the Audit page know about the mailbox. */
export type MailboxStatus =
  | { state: "unknown" }
  // The Quietpost API itself didn't answer.
  | { state: "unreachable" }
  // stalled: an import that hasn't saved anything for a while. It was probably stopped.
  | { state: "known"; mailbox: Mailbox; stalled: boolean };

const POLL_MS = 2_000;
const STALLED_MS = 60_000;
const UNKNOWN: MailboxStatus = { state: "unknown" };
let status: MailboxStatus = UNKNOWN;
let timer: number | undefined;
// Only the newest request may set the status.
let latest = 0;
const listeners = new Set<() => void>();

/** Asks again now, and every two seconds while an import runs and something shows it. */
export function recheckMailbox(): void {
  const mine = ++latest;
  window.clearTimeout(timer);
  api
    .mailbox()
    .then((mailbox): MailboxStatus => {
      const quiet = mailbox.read_at ? Date.now() - Date.parse(mailbox.read_at) : 0;
      return { state: "known", mailbox, stalled: mailbox.state === "reading" && quiet > STALLED_MS };
    })
    .catch((): MailboxStatus => ({ state: "unreachable" }))
    .then((next) => {
      if (mine !== latest) {
        return;
      }
      status = next;
      listeners.forEach((listener) => listener());
      if (listeners.size > 0 && next.state === "known" && next.mailbox.state === "reading") {
        timer = window.setTimeout(recheckMailbox, POLL_MS);
      }
    });
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  // Asked when something first shows it, and again when something shows it after a pause.
  if (listeners.size === 1) {
    recheckMailbox();
  }
  return () => {
    listeners.delete(listener);
    if (listeners.size === 0) {
      window.clearTimeout(timer);
    }
  };
}

export function useMailbox(): MailboxStatus {
  return useSyncExternalStore(
    subscribe,
    () => status,
    () => UNKNOWN
  );
}
