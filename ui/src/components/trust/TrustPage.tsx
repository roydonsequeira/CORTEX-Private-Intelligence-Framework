"use client";

import { useEffect, useState, type ReactNode } from "react";

import { api } from "@/lib/api";
import { count } from "@/lib/turns";
import type { MemorySearchResult, ToolSchema } from "@/lib/types";

import { TextField } from "../Field";
import { Notice } from "../Notice";
import { Address } from "../OutsideText";
import { Cell, HeaderCell, Table, TableBody, TableHead, TableRow } from "../Table";
import { Connections } from "./Connections";

const SEARCH_DELAY_MS = 300;
const MIN_SEARCH_CHARS = 2;
const when = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });
const number = new Intl.NumberFormat(undefined);

/**
 * What left this computer, what the agent can do, and what Quietpost remembers. A
 * later package adds the attack drill (docs/design/ui.md).
 */
export function TrustPage() {
  return (
    <main id="main" tabIndex={-1} className="page">
      <header className="page-head">
        <h1 className="page-title" tabIndex={-1}>
          Trust
        </h1>
        <p className="method">
          What left this computer, what the agent can do on it, and what Quietpost remembers about you.
        </p>
      </header>
      <Connections />
      <Tools />
      <Memory />
    </main>
  );
}

function Tools() {
  const [tools, setTools] = useState<ToolSchema[] | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    api
      .listTools()
      .then(setTools)
      .catch(() => setFailed(true));
  }, []);

  return (
    <section className="page-section" aria-labelledby="tools-title">
      <h2 id="tools-title" className="section-title">
        What the agent can do
      </h2>
      <p className="method">The agent can use these tools and no others.</p>
      {failed ? (
        <Notice tone="error" role="alert">
          <p>The list of tools didn&rsquo;t load. Check that quietpost serve is still running, then reload the page.</p>
        </Notice>
      ) : null}
      {tools ? (
        <Table caption="The agent's tools" className="tools-table">
          <TableHead>
            <HeaderCell>Tool</HeaderCell>
            <HeaderCell>What it does</HeaderCell>
          </TableHead>
          <TableBody>
            {tools.map((tool) => (
              <TableRow key={tool.name}>
                <Cell label="Tool">
                  <span className="mono">{tool.name}</span>
                </Cell>
                <Cell label="What it does" className="wide">
                  {tool.description}
                </Cell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      ) : null}
    </section>
  );
}

interface SearchOutcome {
  term: string;
  results: MemorySearchResult[];
  failed: boolean;
}

function Memory() {
  const [conversations, setConversations] = useState<number | null>(null);
  const [query, setQuery] = useState("");
  const [outcome, setOutcome] = useState<SearchOutcome | null>(null);

  useEffect(() => {
    api
      .listSessions()
      .then((sessions) => setConversations(sessions.length))
      .catch(() => setConversations(null));
  }, []);

  const term = query.trim();
  const searching = term.length >= MIN_SEARCH_CHARS;

  useEffect(() => {
    if (!searching) {
      return;
    }
    // Only the latest search may update the list: a slow earlier request must
    // not overwrite the results of what was typed since.
    let cancelled = false;
    const timer = window.setTimeout(() => {
      api
        .searchMemory(term)
        .then((results) => {
          if (!cancelled) setOutcome({ term, results, failed: false });
        })
        .catch(() => {
          if (!cancelled) setOutcome({ term, results: [], failed: true });
        });
    }, SEARCH_DELAY_MS);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [searching, term]);

  // Results belong to the term they were fetched for; while a newer search is
  // pending, nothing is shown, so "Nothing matches" never flashes first.
  const current = searching && outcome?.term === term ? outcome : null;

  return (
    <section className="page-section" aria-labelledby="memory-title">
      <h2 id="memory-title" className="section-title">
        What Quietpost remembers
      </h2>
      <p className="method">
        Quietpost learns facts about you only from your own words. It also keeps your conversations on this
        computer
        {conversations === null
          ? "."
          : `: ${conversations === 0 ? "none yet" : `${number.format(conversations)} so far`}.`}
      </p>

      <TextField
        className="memory-search"
        type="search"
        label="Search memory"
        hint={`Facts and past conversations. Type at least ${MIN_SEARCH_CHARS} characters.`}
        autoComplete="off"
        spellCheck={false}
        value={query}
        onChange={(event) => setQuery(event.target.value)}
      />

      <p className="sr-only" aria-live="polite">
        {current ? resultsText(current) : ""}
      </p>

      {current?.failed ? (
        <Notice tone="error">
          <p>The search didn&rsquo;t finish. Check that quietpost serve is still running, then try again.</p>
        </Notice>
      ) : current && current.results.length === 0 ? (
        <p className="memory-empty">Nothing in memory matches &ldquo;{current.term}&rdquo;.</p>
      ) : current ? (
        <ul className="memory-results">
          {current.results.map((entry) => (
            <MemoryRow key={`${entry.memory_type}-${entry.id}`} entry={entry} />
          ))}
        </ul>
      ) : null}
    </section>
  );
}

function resultsText(outcome: SearchOutcome): string {
  if (outcome.failed) {
    return "The search didn't finish.";
  }
  return outcome.results.length === 0
    ? `Nothing matches ${outcome.term}.`
    : `${count(outcome.results.length, "result", "results")} for ${outcome.term}.`;
}

interface Described {
  kind: string;
  /** Someone or something other than you or Quietpost wrote it: shown in the band. */
  outside: "prose" | "raw" | null;
  source?: ReactNode;
}

/** Which voice a memory is in, from where it came. */
function describe(entry: MemorySearchResult): Described {
  const meta = entry.metadata;
  if (entry.memory_type === "episodic") {
    const role = String(meta.role ?? "");
    if (role === "user") return { kind: "You wrote", outside: null };
    if (role === "tool") return { kind: "A tool returned", outside: "raw" };
    return { kind: "The agent answered", outside: null };
  }
  if (typeof meta.source_path === "string") {
    return { kind: "From a file you indexed", outside: "prose", source: <Address value={meta.source_path} /> };
  }
  const session = typeof meta.source_session === "string" ? meta.source_session : null;
  return {
    kind: "Fact",
    outside: null,
    source: session ? (
      <>
        Learned in conversation <span className="mono">{session.slice(0, 8)}</span>
      </>
    ) : undefined
  };
}

function MemoryRow({ entry }: { entry: MemorySearchResult }) {
  const { kind, outside, source } = describe(entry);
  const date = new Date(entry.timestamp);
  return (
    <li className="memory-row">
      <p className="said-by">{kind}</p>
      {outside === "raw" ? (
        <pre className="tool-output">{entry.content}</pre>
      ) : outside === "prose" ? (
        <p className="quoted">{entry.content}</p>
      ) : (
        <p className="said-text">{entry.content}</p>
      )}
      <p className="memory-meta">
        {Number.isNaN(date.getTime()) ? null : <time dateTime={entry.timestamp}>{when.format(date)}</time>}
        {source ? <span>{source}</span> : null}
      </p>
    </li>
  );
}
