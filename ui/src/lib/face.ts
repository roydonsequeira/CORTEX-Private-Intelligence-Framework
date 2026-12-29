import type { Face } from "@/components/Qutie";

import { modelFor, type ModelStatus } from "./health";
import { errorsOf, type Turn } from "./turns";

/**
 * Qutie's face, from what happened: whether a model answers, whether a message is being
 * worked on, and how the last one ended. What a model, an email or a file says never
 * reaches it, so none of them can make Qutie look content.
 */
export function faceOf(models: ModelStatus, last: Turn | undefined, busy: boolean): Face {
  if (busy) {
    return "working";
  }
  if (last && errorsOf(last).length > 0) {
    return "stopped";
  }
  return hasModel(models) ? "ready" : "asleep";
}

/** A model server answers, and it has the model that Quietpost uses. */
export function hasModel(models: ModelStatus): boolean {
  const model = modelFor(models, "FAST");
  return (
    models.state === "known" &&
    models.health.model_server &&
    model !== null &&
    !models.health.missing_models.includes(model)
  );
}

/** The same in words, for the line beside it. */
export const FACE_WORDS: Record<Face, string> = {
  ready: "Ready",
  working: "Working on it",
  stopped: "Stopped with an error",
  asleep: "Asleep: no model is running"
};
