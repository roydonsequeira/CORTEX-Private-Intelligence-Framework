"use client";

import { useEffect, useRef, type RefObject } from "react";

import { caretAcross, towards } from "@/lib/gaze";
import { modelFor, type ModelStatus } from "@/lib/health";
import type { ModelCapability } from "@/lib/types";

import { TextArea } from "../Field";
import { SendIcon } from "../icons";
import type { Face } from "../Qutie";
import { Companion } from "./Companion";

// The API refuses longer messages (422); the box stops at the same limit.
const MAX_MESSAGE_CHARS = 8192;
const number = new Intl.NumberFormat(undefined);

type ComposerProps = {
  boxRef: RefObject<HTMLTextAreaElement | null>;
  draft: string;
  onDraft: (draft: string) => void;
  capability: ModelCapability;
  onCapability: (capability: ModelCapability) => void;
  models: ModelStatus;
  /** The agent is still working on the last message. */
  busy: boolean;
  /** Qutie's face, and what it says beside it. */
  face: Face;
  says: string | null;
  onSend: (message: string, capability: ModelCapability) => void;
};

/** The message box, at the foot of Qutie's page: a letter to it, with a stamp to send it. */
export function Composer({
  boxRef,
  draft,
  onDraft,
  capability,
  onCapability,
  models,
  busy,
  face,
  says,
  onSend
}: ComposerProps) {
  const fast = modelFor(models, "FAST");
  const reasoning = modelFor(models, "REASONING");
  // The choice matters only when the two choices use different models.
  const choose = fast !== null && reasoning !== null && fast !== reasoning;
  const companionRef = useRef<HTMLDivElement>(null);

  // Qutie's eyes follow the text cursor while the box is in use. Only the cursor's place
  // counts. What is written has no say in it, nor has the face.
  function look() {
    const box = boxRef.current;
    const companion = companionRef.current;
    if (!box || !companion) {
      return;
    }
    const writing = document.activeElement === box;
    const seat = companion.querySelector(".qutie")?.getBoundingClientRect();
    const paper = box.getBoundingClientRect();
    const turn =
      writing && seat ? towards(seat.left + seat.width / 2, paper.left + caretAcross(box), paper.width / 2) : 0;
    companion.style.setProperty("--look-x", String(turn));
    companion.style.setProperty("--look-y", writing ? "1" : "0");
  }
  useEffect(look);

  function send() {
    const message = draft.trim();
    if (message && !busy) {
      onSend(message, choose ? capability : "FAST");
      onDraft("");
    }
  }

  return (
    <form
      className="composer on-post"
      aria-label="Message Qutie"
      onSubmit={(event) => {
        event.preventDefault();
        send();
      }}
    >
      <div className="composer-in">
        <Companion ref={companionRef} face={face} says={says} />
        <div className="note">
          <TextArea
            ref={boxRef}
            className="note-field"
            label={
              <>
                Dear Qutie,<span className="sr-only"> your message</span>
              </>
            }
            hint="Enter sends it. Shift and Enter start a new line."
            rows={2}
            maxLength={MAX_MESSAGE_CHARS}
            value={draft}
            onChange={(event) => onDraft(event.target.value)}
            onFocus={look}
            onBlur={look}
            onSelect={look}
            onKeyDown={(event) => {
              // isComposing: Enter that confirms an IME candidate (Chinese,
              // Japanese, Korean input) must not send a half-typed message.
              if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
                event.preventDefault();
                send();
              }
            }}
          />
          <button type="submit" className="send" data-struck={busy || undefined} disabled={busy || !draft.trim()}>
            <span className="send-paper">
              <span className="send-print">
                {busy ? <Struck /> : <SendIcon />}
                {busy ? "Working" : "Send"}
              </span>
            </span>
          </button>
          {choose ? (
            <fieldset className="choice">
              <legend>Model</legend>
              <label>
                <input
                  type="radio"
                  name="capability"
                  value="FAST"
                  checked={capability === "FAST"}
                  onChange={() => onCapability("FAST")}
                />
                Fast, <span className="mono">{fast}</span>
              </label>
              <label>
                <input
                  type="radio"
                  name="capability"
                  value="REASONING"
                  checked={capability === "REASONING"}
                  onChange={() => onCapability("REASONING")}
                />
                Reasoning, <span className="mono">{reasoning}</span>
              </label>
            </fieldset>
          ) : null}
          {draft.length > MAX_MESSAGE_CHARS * 0.9 ? (
            <p className="small-text num note-count">
              {number.format(draft.length)} of {number.format(MAX_MESSAGE_CHARS)} characters
            </p>
          ) : null}
        </div>
      </div>
    </form>
  );
}

/** The postmark on a stamp that was used: the letter is on its way. */
function Struck() {
  return (
    <svg className="struck" viewBox="0 0 52 30" aria-hidden="true">
      <circle cx={15} cy={15} r={12.5} />
      <circle cx={15} cy={15} r={7.5} />
      <path d="M31 6q4.5-3.5 9 0t9 0M32.5 12q4.5-3.5 9 0t8 0M32.5 18q4.5-3.5 9 0t8 0M31 24q4.5-3.5 9 0t9 0" />
    </svg>
  );
}
