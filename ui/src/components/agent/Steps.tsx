"use client";

import { useEffect } from "react";

import { count, formatArgs, planOf, seconds, stepItems, type StepItem, type Turn } from "@/lib/turns";
import { useSheetParam } from "@/lib/useSheetParam";

import { CheckIcon, ErrorIcon } from "../icons";
import { Sheet } from "../Sheet";

/**
 * The steps behind one answer, in a sheet: ?steps=<turn> in the URL, so Back
 * closes it like a source. Needs a <Suspense> boundary above it.
 */
export function StepsSheet({ turns }: { turns: Turn[] }) {
  const { value, close } = useSheetParam("steps");
  const index = value === null ? Number.NaN : Number(value);
  const turn = Number.isInteger(index) ? turns[index] : undefined;

  // The conversation lives only in this tab, so after a reload the URL can
  // name steps that are gone.
  useEffect(() => {
    if (value !== null && !turn) {
      close();
    }
  }, [value, turn, close]);

  return (
    <Sheet open={Boolean(turn)} label="Steps" title="How the agent answered" contentKey={value} onClose={close}>
      {turn ? <Steps turn={turn} /> : null}
    </Sheet>
  );
}

function Steps({ turn }: { turn: Turn }) {
  const plan = planOf(turn);
  const items = stepItems(turn);
  return (
    <div className="steps">
      <div className="said">
        <p className="said-by">Your message</p>
        <p className="said-text">{turn.message}</p>
      </div>

      {plan.length > 0 ? (
        <section className="steps-section" aria-labelledby="steps-plan">
          <h3 id="steps-plan" className="steps-heading">
            Plan
          </h3>
          <ol className="plan">
            {plan.map((step, i) => (
              <li key={i}>{step}</li>
            ))}
          </ol>
        </section>
      ) : null}

      <section className="steps-section" aria-labelledby="steps-log">
        <h3 id="steps-log" className="steps-heading">
          What happened
        </h3>
        {items.length === 0 ? (
          <p className="method">Nothing yet. Steps appear here as the agent works.</p>
        ) : (
          <ol className="timeline">
            {items.map((item, i) => (
              <StepRow key={i} item={item} />
            ))}
          </ol>
        )}
        <p className="quiet-note">Times are counted in this browser, from when you sent the message.</p>
      </section>
    </div>
  );
}

function StepRow({ item }: { item: StepItem }) {
  const time = <span className="tl-time">{seconds(item.at / 1000)}</span>;
  switch (item.kind) {
    case "step":
      return (
        <li className="tl-item">
          <p className="tl-line">
            <span>
              Step {item.step}: {item.description}
            </span>
            {time}
          </p>
        </li>
      );
    case "call":
      return (
        <li className="tl-item">
          <p className="tl-line">
            <span>
              Called <span className="mono">{item.tool}</span> with
            </span>
            {time}
          </p>
          <pre className="code-box" tabIndex={0} aria-label={`What the agent sent to ${item.tool}`}>
            {formatArgs(item.args)}
          </pre>
        </li>
      );
    case "result":
      return (
        <li className="tl-item" data-failed={item.ok ? undefined : true}>
          <p className="tl-line">
            <span className="tl-text">
              {item.ok ? <CheckIcon /> : <ErrorIcon />}
              <span>
                <span className="mono">{item.tool}</span> {item.ok ? "returned" : "failed"}
              </span>
            </span>
            {time}
          </p>
          {/* Whatever a tool returns can hold text from a web page or a file,
              so it sits in a band like any other outside text. */}
          <pre className="tool-output" tabIndex={0} aria-label={`What ${item.tool} returned`}>
            {item.text}
          </pre>
        </li>
      );
    case "error":
      return (
        <li className="tl-item" data-failed>
          <p className="tl-line">
            <span className="tl-text">
              <ErrorIcon />
              <span>{item.message}</span>
            </span>
            {time}
          </p>
        </li>
      );
    case "done":
      return (
        <li className="tl-item">
          <p className="tl-line">
            <span>Finished after {count(item.steps, "step", "steps")}</span>
            {time}
          </p>
        </li>
      );
  }
}
