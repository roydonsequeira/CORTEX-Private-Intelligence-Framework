import type { ModelCapability, TimedEvent } from "./types";

/** One message you sent, and everything the agent did about it. */
export interface Turn {
  message: string;
  capability: ModelCapability;
  /** When the message was sent, in this browser's clock (ms). */
  sentAt: number;
  events: TimedEvent[];
}

type Of<T extends TimedEvent["type"]> = Extract<TimedEvent, { type: T }>;

export function groupTurns(events: TimedEvent[]): Turn[] {
  const turns: Turn[] = [];
  for (const event of events) {
    if (event.type === "user") {
      turns.push({ message: event.value, capability: event.capability, sentAt: event.at, events: [] });
    } else if (turns.length > 0) {
      turns[turns.length - 1].events.push(event);
    }
  }
  return turns;
}

/** The answer so far. Text before a token_reset was preamble to a tool call, not the answer. */
export function answerText(turn: Turn): string {
  const lastReset = turn.events.map((event) => event.type).lastIndexOf("token_reset");
  return turn.events
    .slice(lastReset + 1)
    .filter((event): event is Of<"token"> => event.type === "token")
    .map((event) => event.value)
    .join("");
}

export function planOf(turn: Turn): string[] {
  const plan = turn.events.find((event): event is Of<"plan"> => event.type === "plan");
  return plan?.steps ?? [];
}

export function errorsOf(turn: Turn): string[] {
  return turn.events.filter((event): event is Of<"error"> => event.type === "error").map((event) => event.message);
}

export function isFinished(turn: Turn): boolean {
  return turn.events.some((event) => event.type === "done" || event.type === "error");
}

/** What the agent is doing now, for the line under your message and for screen readers. */
export function phaseOf(turn: Turn): string {
  const last = [...turn.events].reverse().find((event) => event.type !== "session_id");
  switch (last?.type) {
    case undefined:
      return "Starting";
    case "plan":
      return "Planning";
    case "step_start":
      return `Working on step ${last.step}`;
    case "tool_call":
      return `Running ${last.tool}`;
    case "tool_result":
      return `Reading what ${last.tool ?? "the tool"} returned`;
    case "token":
      return "Writing the answer";
    default:
      return "Working";
  }
}

/** How a turn ended, for screen readers on whichever page is open by then. */
export function outcomeOf(turn: Turn): string {
  if (errorsOf(turn).length > 0) {
    return "Qutie stopped with an error.";
  }
  const { steps, toolCalls } = summarize(turn);
  return `Qutie has answered: ${count(steps, "step", "steps")}, ${count(toolCalls, "tool call", "tool calls")}.`;
}

export interface Summary {
  steps: number;
  toolCalls: number;
  failedCalls: number;
  /** From sending to the last event; null while the agent is still working. */
  seconds: number | null;
}

export function summarize(turn: Turn): Summary {
  const done = turn.events.find((event): event is Of<"done"> => event.type === "done");
  const last = turn.events[turn.events.length - 1];
  return {
    steps: done?.steps_taken ?? turn.events.filter((event) => event.type === "step_start").length,
    toolCalls: turn.events.filter((event) => event.type === "tool_call").length,
    failedCalls: turn.events.filter((event) => event.type === "tool_result" && !event.success).length,
    seconds: isFinished(turn) && last ? (last.at - turn.sentAt) / 1000 : null
  };
}

/** What happened, in order, for the steps sheet. `at` is ms after sending. */
export type StepItem =
  | { kind: "step"; at: number; step: number; description: string }
  | { kind: "call"; at: number; tool: string; args: Record<string, unknown> }
  | { kind: "result"; at: number; tool: string; ok: boolean; text: string }
  | { kind: "error"; at: number; message: string }
  | { kind: "done"; at: number; steps: number };

export function stepItems(turn: Turn): StepItem[] {
  const items: StepItem[] = [];
  for (const event of turn.events) {
    const at = event.at - turn.sentAt;
    switch (event.type) {
      case "step_start":
        items.push({ kind: "step", at, step: event.step, description: event.description });
        break;
      case "tool_call":
        items.push({ kind: "call", at, tool: event.tool, args: event.args });
        break;
      case "tool_result":
        items.push({
          kind: "result",
          at,
          tool: event.tool ?? "The tool",
          ok: event.success,
          text: event.error ?? event.output
        });
        break;
      case "error":
        items.push({ kind: "error", at, message: event.message });
        break;
      case "done":
        items.push({ kind: "done", at, steps: event.steps_taken });
        break;
      default:
        break;
    }
  }
  return items;
}

/** A tool's arguments as the agent sent them; a lone string (code, a path) as itself. */
export function formatArgs(args: Record<string, unknown>): string {
  const entries = Object.entries(args);
  if (entries.length === 1 && typeof entries[0][1] === "string") {
    return entries[0][1];
  }
  return JSON.stringify(args, null, 2);
}

const wholeNumber = new Intl.NumberFormat(undefined);
const tenths = new Intl.NumberFormat(undefined, { minimumFractionDigits: 1, maximumFractionDigits: 1 });

/** "1 step", "2 steps", with the number in the browser's locale. */
export function count(n: number, one: string, many: string): string {
  return `${wholeNumber.format(n)} ${n === 1 ? one : many}`;
}

/** Seconds with one decimal, such as "3.4 s". */
export function seconds(value: number): string {
  return `${tenths.format(value)} s`;
}
