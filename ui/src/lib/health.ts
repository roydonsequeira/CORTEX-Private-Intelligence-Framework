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
const listeners = new Set<() => void>();

function publish(next: ModelStatus) {
  status = next;
  listeners.forEach((listener) => listener());
}

/** Asks the API once more, for example after a message failed. */
export function recheckModels(): void {
  asked = true;
  api
    .health()
    .then((health) => publish({ state: "known", health }))
    .catch(() => publish({ state: "unreachable" }));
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
