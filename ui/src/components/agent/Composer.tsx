"use client";

import type { Ref } from "react";

import { modelFor, type ModelStatus } from "@/lib/health";
import type { ModelCapability } from "@/lib/types";

import { Button } from "../Button";
import { TextArea } from "../Field";
import { SendIcon } from "../icons";

// The API refuses longer messages (422); the box stops at the same limit.
const MAX_MESSAGE_CHARS = 8192;
const number = new Intl.NumberFormat(undefined);

type ComposerProps = {
  boxRef: Ref<HTMLTextAreaElement>;
  draft: string;
  onDraft: (draft: string) => void;
  capability: ModelCapability;
  onCapability: (capability: ModelCapability) => void;
  models: ModelStatus;
  /** The agent is still working on the last message. */
  busy: boolean;
  onSend: (message: string, capability: ModelCapability) => void;
};

/** The message box, at the foot of the Agent page. */
export function Composer({ boxRef, draft, onDraft, capability, onCapability, models, busy, onSend }: ComposerProps) {
  const fast = modelFor(models, "FAST");
  const reasoning = modelFor(models, "REASONING");
  // The choice matters only when the two choices use different models.
  const choose = fast !== null && reasoning !== null && fast !== reasoning;

  function send() {
    const message = draft.trim();
    if (message && !busy) {
      onSend(message, choose ? capability : "FAST");
      onDraft("");
    }
  }

  return (
    <form
      className="composer"
      aria-label="Message the agent"
      onSubmit={(event) => {
        event.preventDefault();
        send();
      }}
    >
      <TextArea
        ref={boxRef}
        label="Message"
        hint="Enter sends it. Shift and Enter start a new line."
        rows={2}
        maxLength={MAX_MESSAGE_CHARS}
        value={draft}
        onChange={(event) => onDraft(event.target.value)}
        onKeyDown={(event) => {
          // isComposing: Enter that confirms an IME candidate (Chinese,
          // Japanese, Korean input) must not send a half-typed message.
          if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
            event.preventDefault();
            send();
          }
        }}
      />
      <div className="composer-bar">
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
          <span className="small-text num composer-count">
            {number.format(draft.length)} of {number.format(MAX_MESSAGE_CHARS)} characters
          </span>
        ) : null}
        <Button type="submit" variant="primary" icon={SendIcon} disabled={busy || !draft.trim()}>
          {busy ? "Working" : "Send"}
        </Button>
      </div>
    </form>
  );
}
