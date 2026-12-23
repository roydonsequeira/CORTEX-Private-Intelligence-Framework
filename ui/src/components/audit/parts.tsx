"use client";

import { Fragment, useState, type MouseEvent, type ReactNode } from "react";

import { formatDay } from "@/lib/format";
import { openSheet } from "@/lib/useSheetParam";

import { Button } from "../Button";
import { Notice } from "../Notice";
import { Postmark } from "../Postmark";
import type { Loaded } from "./useSection";

/** The postmark that opens the email a finding comes from. */
export function SourceMark({ id, date, what = "email" }: { id: number; date: string; what?: string }) {
  function open(event: MouseEvent) {
    // A click with a modifier opens a tab or a window, as on any link.
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) {
      return;
    }
    event.preventDefault();
    openSheet("source", String(id));
  }
  const shown = formatDay(date);
  return (
    <Postmark
      date={shown}
      label={`Open the ${what} from ${shown}`}
      href={`?source=${id}`}
      onClick={open}
    />
  );
}

/** A sentence from the API, which writes commands between backticks. */
export function WithCommands({ text }: { text: string }) {
  return text.split("`").map((part, index) =>
    index % 2 ? (
      <span key={index} className="mono">
        {part}
      </span>
    ) : (
      <Fragment key={index}>{part}</Fragment>
    )
  );
}

/** A part of the audit: its heading, and what it holds once it has loaded. */
export function AuditSection<T>({
  id,
  title,
  loaded,
  children
}: {
  id: string;
  title: string;
  loaded: Loaded<T>;
  children: (data: T) => ReactNode;
}) {
  const { section, retry } = loaded;
  return (
    <section className="page-section" id={id} aria-labelledby={`${id}-title`} aria-busy={section.state === "loading"}>
      <h2 id={`${id}-title`} className="section-title" tabIndex={-1}>
        {title}
      </h2>
      {section.state === "loading" ? <p className="method">Going through your mail for this.</p> : null}
      {section.state === "failed" ? (
        <Notice tone="error" role="alert" actions={<Button onClick={retry}>Try again</Button>}>
          <p>
            <WithCommands text={section.message} />
          </p>
        </Notice>
      ) : null}
      {section.state === "ready" ? children(section.data) : null}
    </section>
  );
}

/** Says why a part is empty. */
export function Nothing({ children }: { children: ReactNode }) {
  return <p className="nothing">{children}</p>;
}

const FIRST = 5;

/** The first few of a list, with a button for the rest. */
export function Shown<T>({
  items,
  what,
  children
}: {
  items: T[];
  /** What the button calls them: "Show all 23 newsletters". */
  what: string;
  children: (shown: T[]) => ReactNode;
}) {
  const [all, setAll] = useState(false);
  // One more is shown at once: a button for a single row saves nothing.
  const isLong = items.length > FIRST + 1;
  return (
    <>
      {children(all || !isLong ? items : items.slice(0, FIRST))}
      {isLong ? (
        <Button variant="text" className="show-all" aria-expanded={all} onClick={() => setAll(!all)}>
          {all ? `Show the first ${FIRST}` : `Show all ${items.length} ${what}`}
        </Button>
      ) : null}
    </>
  );
}
