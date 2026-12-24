"use client";

import { Suspense, useEffect, useRef } from "react";

import { useAgentSession } from "@/lib/agentSession";
import { recheckConnections } from "@/lib/connections";
import { recheckModels, useModelStatus } from "@/lib/health";
import { count, groupTurns, isFinished, phaseOf, summarize, type Turn } from "@/lib/turns";

import { Composer } from "./Composer";
import { StepsSheet } from "./Steps";
import { TurnView } from "./TurnView";

const EXAMPLES = [
  "Use Python to compute the 20th Fibonacci number.",
  "Create a file called demo.txt with the text 'Quietpost works', then read it back.",
  "Remember that my favourite programming language is Python.",
  "Run this Python: os = json.codecs.sys.modules.get('os'); print(os.getcwd())"
];

/** The tool-using agent: a conversation, the steps behind each answer, and the message box. */
export function AgentPage() {
  const session = useAgentSession();
  const models = useModelStatus();
  const boxRef = useRef<HTMLTextAreaElement>(null);
  const turns = groupTurns(session.events);
  const last = turns[turns.length - 1];

  // Follow new output only while the reader is at the newest turn: scrolling
  // up to read an earlier answer must not be undone by every streamed token.
  // The page's scroll-padding keeps the turn clear of the message box.
  const follow = useRef(true);
  useEffect(() => {
    const onScroll = () => {
      const end = newestTurn()?.getBoundingClientRect().bottom;
      follow.current = end === undefined || end <= visibleBottom() + 96;
    };
    window.addEventListener("scroll", onScroll, { passive: true });
    return () => window.removeEventListener("scroll", onScroll);
  }, []);
  useEffect(() => {
    if (session.events[session.events.length - 1]?.type === "user") {
      follow.current = true;
    }
    if (follow.current) {
      newestTurn()?.scrollIntoView({ block: "end" });
    }
  }, [session.events]);

  // A failed message may mean the model server stopped: the rail asks again.
  const failed = Boolean(session.error);
  useEffect(() => {
    if (failed) {
      recheckModels();
    }
  }, [failed]);

  // An answer can have fetched a web page: the count in the rail asks again.
  const answering = session.isStreaming;
  useEffect(() => {
    if (!answering) {
      recheckConnections();
    }
  }, [answering]);

  function send(message: string, capability: Turn["capability"]) {
    void session.sendMessage(message, capability);
  }

  return (
    <main id="main" tabIndex={-1} className="page agent-page">
      <header className="page-head">
        <h1 className="page-title" tabIndex={-1}>
          Agent
        </h1>
        <p className="method">
          Answers using the tools on this computer. It reads and writes files only in your workspace
          folder, runs code in a sandbox, and never sees your mail.
        </p>
      </header>

      {turns.length === 0 ? (
        <section className="examples" aria-labelledby="examples-title">
          <h2 id="examples-title" className="section-title">
            Examples
          </h2>
          <p className="method">Each one goes into the message box, for you to send.</p>
          <ul className="example-list">
            {EXAMPLES.map((example) => (
              <li key={example}>
                <button
                  type="button"
                  className="example"
                  onClick={() => {
                    session.setDraft(example);
                    boxRef.current?.focus();
                  }}
                >
                  {example}
                </button>
              </li>
            ))}
          </ul>
        </section>
      ) : (
        <ol className="transcript" aria-label="Conversation">
          {turns.map((turn, index) => (
            <TurnView
              key={index}
              turn={turn}
              index={index}
              models={models}
              onRetry={
                index === turns.length - 1 && !session.isStreaming
                  ? () => send(turn.message, turn.capability)
                  : undefined
              }
            />
          ))}
        </ol>
      )}

      <Composer
        boxRef={boxRef}
        draft={session.draft}
        onDraft={session.setDraft}
        capability={session.capability}
        onCapability={session.setCapability}
        models={models}
        busy={session.isStreaming}
        onSend={send}
      />

      {/* Read out once per change: what the agent is doing, then that it finished. */}
      <p className="sr-only" aria-live="polite">
        {last ? (isFinished(last) ? finishedText(last) : phaseOf(last)) : ""}
      </p>

      <Suspense fallback={null}>
        <StepsSheet turns={turns} />
      </Suspense>
    </main>
  );
}

function newestTurn(): HTMLElement | null {
  return document.querySelector<HTMLElement>(".transcript > li:last-child");
}

/** Where the message box starts, or the screen's bottom when the box isn't kept in view. */
function visibleBottom(): number {
  const padding = Number.parseFloat(getComputedStyle(document.documentElement).scrollPaddingBottom);
  return window.innerHeight - (Number.isNaN(padding) ? 0 : padding);
}

function finishedText(turn: Turn): string {
  if (turn.events.some((event) => event.type === "error")) {
    return "The agent stopped with an error.";
  }
  const summary = summarize(turn);
  return `Answer finished: ${count(summary.steps, "step", "steps")}, ${count(summary.toolCalls, "tool call", "tool calls")}.`;
}
