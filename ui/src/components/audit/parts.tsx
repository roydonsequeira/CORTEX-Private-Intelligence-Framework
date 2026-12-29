"use client";

import { useState, type MouseEvent, type ReactNode } from "react";

import { formatDay } from "@/lib/format";
import type { Loaded } from "@/lib/useSection";
import { openSheet } from "@/lib/useSheetParam";

import { Button } from "../Button";
import { Cover } from "../Cover";
import { Notice } from "../Notice";
import { Postmark } from "../Postmark";
import type { Spot } from "../Stamp";
import { WithCommands } from "../WithCommands";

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

/** A part of the audit: its heading, and what it holds once it has loaded. */
export function AuditSection<T>({
  id,
  title,
  spot,
  loaded,
  intro,
  picture,
  children
}: {
  id: string;
  title: string;
  spot: Spot;
  loaded: Loaded<T>;
  /** How it was found. */
  intro?: (data: T) => ReactNode;
  /** The picture on the section's stamp, and how to read it; null when there is nothing to draw. */
  picture?: (data: T) => { art: ReactNode; legend: ReactNode } | null;
  children: (data: T) => ReactNode;
}) {
  const { section, retry } = loaded;
  const data = section.state === "ready" ? section.data : null;
  return (
    <Cover
      id={id}
      title={title}
      spot={spot}
      busy={section.state === "loading"}
      intro={data && intro ? intro(data) : null}
      picture={(data && picture?.(data)) ?? undefined}
    >
      {section.state === "loading" ? <p className="method">Going through your mail for this.</p> : null}
      {section.state === "failed" ? (
        <Notice tone="error" role="alert" actions={<Button onClick={retry}>Try again</Button>}>
          <p>
            <WithCommands text={section.message} />
          </p>
        </Notice>
      ) : null}
      {data ? children(data) : null}
    </Cover>
  );
}

/** A row's figure: the number large, and what it counts. */
export function Figure({ value, unit, before }: { value: string; unit: string; before?: string }) {
  return (
    <p className="figure">
      {before ? <span className="sr-only">{before} </span> : null}
      <span className="figure-value">{value}</span> <span className="figure-unit">{unit}</span>
    </p>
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
