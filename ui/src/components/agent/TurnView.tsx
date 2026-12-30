import { modelFor, type ModelStatus } from "@/lib/health";
import {
  answerText,
  count,
  errorsOf,
  isFinished,
  phaseOf,
  seconds,
  summarize,
  type Turn
} from "@/lib/turns";
import { openSheet } from "@/lib/useSheetParam";

import { Button } from "../Button";
import { RetryIcon, WarningIcon } from "../icons";
import { Notice } from "../Notice";
import { Answer } from "./Answer";

type TurnViewProps = {
  turn: Turn;
  index: number;
  models: ModelStatus;
  /** Shown on the last turn when it failed and nothing is running. */
  onRetry?: () => void;
};

/** One message and what the agent did with it. */
export function TurnView({ turn, index, models, onRetry }: TurnViewProps) {
  const answer = answerText(turn);
  const finished = isFinished(turn);
  const errors = errorsOf(turn);
  const summary = summarize(turn);
  const model = modelFor(models, turn.capability);
  // After an error before anything ran, "0 steps, 0 tool calls" says nothing.
  const ranNothing = errors.length > 0 && summary.steps === 0 && summary.toolCalls === 0;

  return (
    <li className="turn">
      <div className="said said-you">
        <p className="said-by">You</p>
        <p className="said-text">{turn.message}</p>
      </div>

      {answer ? (
        <div className="said said-model">
          <p className="said-by">
            Written by {model ? <span className="mono">{model}</span> : "the model"}
          </p>
          <Answer text={answer} />
        </div>
      ) : null}

      {!finished && !answer ? <p className="turn-status">{phaseOf(turn)}</p> : null}

      {errors.map((message, i) => (
        <Notice
          key={i}
          tone="error"
          actions={
            onRetry ? (
              <Button icon={RetryIcon} onClick={onRetry}>
                Try again
              </Button>
            ) : undefined
          }
        >
          <p>{message}</p>
        </Notice>
      ))}

      {summary.failedCalls > 0 ? (
        <p className="turn-failed">
          <WarningIcon />
          <span>{count(summary.failedCalls, "tool call failed", "tool calls failed")}</span>
        </p>
      ) : null}

      {turn.events.length > 0 ? (
        <p className="turn-meta">
          {summary.seconds !== null && !ranNothing ? (
            <span>
              {count(summary.steps, "step", "steps")}, {count(summary.toolCalls, "tool call", "tool calls")},{" "}
              {seconds(summary.seconds)}
            </span>
          ) : null}
          <button type="button" className="btn btn-text" onClick={() => openSheet("steps", String(index))}>
            Show steps
          </button>
        </p>
      ) : null}
    </li>
  );
}
