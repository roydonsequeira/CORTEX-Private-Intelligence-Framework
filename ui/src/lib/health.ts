"use client";

import { useSyncExternalStore } from "react";

import { api } from "./api";
import type { HealthResponse, ModelCapability } from "./types";

/** What the rail and the message box know about the models. */
export type ModelStatus =
  | { state: "unknown" }
  // The Quietpost API itself didn't answer.
  | { state: "unreachable" }
  | { state: "known"; health: HealthResponse };

const UNKNOWN: ModelStatus = { state: "unknown" };
let status: ModelStatus = UNKNOWN;
let asked = false;
// Only the newest request may set the status.
let latest = 0;
const listeners = new Set<() => void>();

/** Asks the API once more. The shell does so whenever an answer has ended. */
export function recheckModels(): void {
  asked = true;
  const mine = ++latest;
  api
    .health()
    .then((health): ModelStatus => ({ state: "known", health }))
    .catch((): ModelStatus => ({ state: "unreachable" }))
    .then((next) => {
      if (mine === latest) {
        status = next;
        listeners.forEach((listener) => listener());
      }
    });
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  // Asked once per page load, when something first shows it; never polled.
  if (!asked) {
    recheckModels();
  }
  return () => {
    listeners.delete(listener);
  };
}

export function useModelStatus(): ModelStatus {
  return useSyncExternalStore(
    subscribe,
    () => status,
    () => UNKNOWN
  );
}

/** The model a choice sends to, as the model server names it; null if not known. */
export function modelFor(status: ModelStatus, capability: ModelCapability): string | null {
  if (status.state !== "known") {
    return null;
  }
  const { model, reasoning_model } = status.health;
  return capability === "REASONING" ? (reasoning_model ?? model) : model;
}
