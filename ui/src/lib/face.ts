import type { Face } from "@/components/Qutie";

import { modelFor, type ModelStatus } from "./health";
import { errorsOf, phaseOf, type Turn } from "./turns";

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

/** What each face shows, in words. */
export const FACE_WORDS: Record<Face, string> = {
  ready: "Ready",
  working: "Working on it",
  stopped: "Stopped with an error",
  asleep: "Asleep: no model is running"
};

/**
 * What Qutie says beside the message box: the step it is at while it works, and else what
 * its face shows. The steps are events too. An answer or an email can't put words here.
 */
export function sayingOf(face: Face, models: ModelStatus, last: Turn | undefined): string | null {
  if (face === "working" && last) {
    return phaseOf(last);
  }
  return face === "ready" ? "Ready when you are" : wordsFor(face, models);
}

/** The words for a face, but not that it is asleep before the model server has been asked. */
export function wordsFor(face: Face, models: ModelStatus): string | null {
  return face === "asleep" && models.state !== "known" ? null : FACE_WORDS[face];
}
