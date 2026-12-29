"use client";

import { useRef, useState } from "react";

import { api } from "@/lib/api";
import { formatDay, formatNumber } from "@/lib/format";
import type { Waiting, WaitingEntry } from "@/lib/mail";
import { count } from "@/lib/turns";
import type { Loaded } from "@/lib/useSection";

import { MOST, Rays } from "../art";
import { Button } from "../Button";
import { OutsideText } from "../OutsideText";
import { dismissToast, toast } from "../Toast";
import { AuditSection, Figure, Nothing, Shown, SourceMark } from "./parts";

export function waitingOnYou(data: Waiting): WaitingEntry[] {
  return data.entries.filter((entry) => entry.known && !entry.dismissed);
}

/** How many people sent these: someone can wait for two answers. */
export function peopleIn(entries: WaitingEntry[]): number {
  return new Set(entries.map((entry) => entry.from_addr)).size;
}

/** People whose last email asks for something and has no answer. */
export function WaitingSection({ loaded }: { loaded: Loaded<Waiting> }) {
  const [showDismissed, setShowDismissed] = useState(false);
  // A toast with Undo stays until it is closed. The newest replaces the one before, so
  // that clearing ten emails doesn't leave ten of them.
  const lastToast = useRef<number | null>(null);
  function say(...message: Parameters<typeof toast>) {
    if (lastToast.current !== null) {
      dismissToast(lastToast.current);
    }
    lastToast.current = toast(...message);
  }

  function set(entry: WaitingEntry, dismissed: boolean) {
    const mark = (to: boolean) =>
      loaded.change((data) => ({
        entries: data.entries.map((e) => (e.message_id === entry.message_id ? { ...e, dismissed: to } : e))
      }));
    mark(dismissed);
    api
      .setDismissed(entry.message_id, dismissed)
      .then(() => {
        if (dismissed) {
          say("Taken off the list", { action: { label: "Undo", onClick: () => set(entry, false) } });
        } else {
          say("Back on the list");
        }
      })
      .catch(() => {
        mark(!dismissed);
        say("That wasn't saved. Check that quietpost serve is still running, then try again.");
      });
  }

  return (
    <AuditSection
      id="waiting"
      title="People waiting on you"
      spot="tomato"
      loaded={loaded}
      intro={(data) => {
        const known = waitingOnYou(data);
        return (
          <p className="method">
            {known.length > peopleIn(known)
              ? `${count(known.length, "email", "emails")} from ${count(peopleIn(known), "person", "people")}. `
              : null}
            Each one is the last email in its conversation, asks you for something, and has no answer from you in this
            mailbox. Rules find these, not a model, and an answer by phone doesn&rsquo;t show here, so dismiss the ones
            that need nothing.
          </p>
        );
      }}
      picture={(data) => {
        const known = waitingOnYou(data);
        return known.length > 0
          ? {
              art: <Rays days={known.map((entry) => entry.days)} />,
              legend: (
                <>
                  Each ray is one email{known.length > MOST.rays ? `, for the ${MOST.rays} that have waited longest` : ""}.
                  The longer it has waited, the longer the ray.
                </>
              )
            }
          : null;
      }}
    >
      {(data) => {
        const known = waitingOnYou(data);
        const strangers = data.entries.filter((entry) => !entry.known && !entry.dismissed);
        const dismissed = data.entries.filter((entry) => entry.dismissed);
        return (
          <>
            {known.length === 0 ? (
              <Nothing>Nobody you write to is waiting for an answer.</Nothing>
            ) : (
              <Shown items={known} what="emails">
                {(shown) => <Rows entries={shown} action="Dismiss" onAction={(entry) => set(entry, true)} />}
              </Shown>
            )}
            {strangers.length > 0 ? (
              <div className="subsection">
                <h3 className="sub-title">People you&rsquo;ve never written to</h3>
                <p className="method">They ask you for something too. Some are selling, and some may be a trick.</p>
                <Shown items={strangers} what="emails">
                  {(shown) => <Rows entries={shown} action="Dismiss" onAction={(entry) => set(entry, true)} />}
                </Shown>
              </div>
            ) : null}
            {dismissed.length > 0 ? (
              <div className="subsection">
                <Button variant="text" aria-expanded={showDismissed} onClick={() => setShowDismissed(!showDismissed)}>
                  {showDismissed ? "Hide what you dismissed" : `Show what you dismissed (${dismissed.length})`}
                </Button>
                {showDismissed ? (
                  <Rows entries={dismissed} action="Put back" onAction={(entry) => set(entry, false)} />
                ) : null}
              </div>
            ) : null}
          </>
        );
      }}
    </AuditSection>
  );
}

/** The row is about to go: focus moves to the same button in the next one, or to the heading. */
function leaveRow(button: HTMLButtonElement) {
  const row = button.closest("li");
  const next = row?.nextElementSibling ?? row?.previousElementSibling;
  const target = next?.querySelector("button") ?? document.getElementById("waiting-title");
  target?.focus({ preventScroll: true });
}

function Rows({
  entries,
  action,
  onAction
}: {
  entries: WaitingEntry[];
  action: string;
  onAction: (entry: WaitingEntry) => void;
}) {
  return (
    <ul className="rows rows-waiting">
      {entries.map((entry) => (
        <li key={entry.message_id} className="row">
          <OutsideText
            name={entry.from_name}
            address={entry.from_addr}
            subject={entry.subject || undefined}
            quote={entry.ask}
          />
          <div className="cell">
            {entry.days > 0 ? (
              <Figure before="Waiting" value={formatNumber(entry.days)} unit={entry.days === 1 ? "day" : "days"} />
            ) : (
              <p>Less than a day</p>
            )}
            {entry.wrote_since ? (
              <p className="cell-note">You wrote to them on {formatDay(entry.wrote_since)}, not in this thread</p>
            ) : null}
          </div>
          <div className="row-end">
            <SourceMark id={entry.message_id} date={entry.date} />
            <Button
              variant="quiet"
              aria-label={`${action}: ${entry.from_addr}`}
              onClick={(event) => {
                leaveRow(event.currentTarget);
                onAction(entry);
              }}
            >
              {action}
            </Button>
          </div>
        </li>
      ))}
    </ul>
  );
}
