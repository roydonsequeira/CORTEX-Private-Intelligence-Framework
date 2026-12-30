"use client";

import { useState, type ReactNode } from "react";

import { api } from "@/lib/api";
import type { ConnectionEntry, Connections as Record } from "@/lib/connections";
import { formatDate, formatDateTime, formatNumber, formatStamp } from "@/lib/format";
import { count } from "@/lib/turns";
import { useSection } from "@/lib/useSection";

import { Guarded } from "../art";
import { Button } from "../Button";
import { Cancel } from "../Cancel";
import { Cover } from "../Cover";
import { Hero } from "../Hero";
import { CloseIcon } from "../icons";
import { Notice } from "../Notice";
import { Address, Reasons } from "../OutsideText";
import { Stamp, StampSheet } from "../Stamp";
import { Cell, HeaderCell, Table, TableBody, TableHead, TableRow } from "../Table";
import { WithCommands } from "../WithCommands";

const FIRST = 10;
const MORE = 50;
const LIMITS = "connections-limits";

const load = () => api.connections(FIRST);

/**
 * The top of the Trust page and its first section: every connection that left this
 * computer, and each one that was refused. `stamps` and `children` are those of the
 * page's other sections.
 */
export function ConnectionsView({ stamps, children }: { stamps: ReactNode; children: ReactNode }) {
  const { section, retry, change } = useSection(load, "");
  const record = section.state === "ready" ? section.data : null;
  // Struck only on a record that still matches itself.
  const last = record && record.broken_at === null ? record.last : null;
  return (
    <>
      <Hero
        title="Trust"
        aside={last ? <Cancel date={last} above="Newest connection" below="record intact" /> : null}
        stamps={
          <StampSheet label="What Quietpost did and can do">
            <ConnectionsStamp record={record} failed={section.state === "failed"} />
            {stamps}
          </StampSheet>
        }
      >
        <p className="method">
          What left this computer, what the agent can do on it, and what Quietpost remembers about you.
        </p>
      </Hero>
      <div className="page-body">
        <Cover
          id="connections"
          title="Connections"
          spot="heather"
          busy={section.state === "loading"}
          intro={
            <p className="method">
              Quietpost writes down each connection to another computer before it makes it. If it can&rsquo;t write it
              down, it doesn&rsquo;t connect.
            </p>
          }
          picture={
            record
              ? {
                  art: <Guarded made={record.made} refused={record.refused} />,
                  legend: (
                    <>
                      The middle is this computer, and the ring is the guard. A line to a dot outside is a connection. A
                      line that ends inside the ring was refused.
                    </>
                  )
                }
              : undefined
          }
        >
          {section.state === "failed" ? (
            <Notice tone="error" role="alert" actions={<Button onClick={retry}>Try again</Button>}>
              <p>
                <WithCommands text={section.message} />
              </p>
            </Notice>
          ) : null}
          {record ? <Listed record={record} change={change} /> : null}
        </Cover>
        {children}
      </div>
    </>
  );
}

function ConnectionsStamp({ record, failed }: { record: Record | null; failed: boolean }) {
  const base = { spot: "heather", href: "#connections", wide: true } as const;
  if (!record) {
    return <Stamp {...base} value={null} caption={failed ? "The record can't be read" : "Reading the record"} />;
  }
  const refused = record.refused > 0 ? `, and ${count(record.refused, "was", "were")} refused` : "";
  return (
    <Stamp
      {...base}
      value={record.made}
      caption={`${record.made === 1 ? "connection" : "connections"} from Quietpost to other computers${refused}`}
    >
      <Guarded made={record.made} refused={record.refused} />
    </Stamp>
  );
}

function Listed({
  record,
  change
}: {
  record: Record;
  change: (update: (now: Record) => Record) => void;
}) {
  return (
    <>
      <p className="record-counts">
        <Counts record={record} />
      </p>
      {record.broken_at !== null ? (
        <Notice tone="error">
          <p>
            Entry {record.broken_at} is missing or doesn&rsquo;t match the one before it, so the record was changed
            after it was written. Don&rsquo;t rely on it from there on.
          </p>
        </Notice>
      ) : null}
      {record.entries.length > 0 ? (
        <Table caption="Connections, the newest first" className="connections-table">
          <TableHead>
            <HeaderCell>When</HeaderCell>
            <HeaderCell>Where</HeaderCell>
            <HeaderCell>What for</HeaderCell>
          </TableHead>
          <TableBody>
            {record.entries.map((entry) => (
              <Row key={entry.id} entry={entry} broken={entry.id === record.broken_at} />
            ))}
          </TableBody>
        </Table>
      ) : null}
      <p className="sr-only" aria-live="polite">
        {record.entries.length > FIRST
          ? `Showing ${formatNumber(record.entries.length)} of ${count(record.made + record.refused, "entry", "entries")}.`
          : ""}
      </p>
      {record.more ? <Older record={record} change={change} /> : null}
      <p id={LIMITS} className="record-limits" tabIndex={-1}>
        This list leaves out connections that stay on this computer, such as to a model running here, name lookups
        (DNS), and whatever Ollama and your other programs connect to. It is kept in{" "}
        <span className="mono">{record.file}</span>.
      </p>
    </>
  );
}

function Counts({ record }: { record: Record }) {
  const { made, refused, today, first, broken_at } = record;
  const refusals = refused > 0 ? ` ${count(refused, "was", "were")} refused.` : "";
  if (made === 0) {
    return <>No connections to other computers yet.{refusals}</>;
  }
  return (
    <>
      <strong>{count(made, "connection to another computer", "connections to other computers")}</strong>
      {first ? ` since ${formatDate(first)}` : ""}, {today === 0 ? "none" : count(today, "of them", "of them")} today.
      {refusals}
      {broken_at === null ? " Each entry is tied to the one before it, and they all still match." : ""}
    </>
  );
}

function Row({ entry, broken }: { entry: ConnectionEntry; broken: boolean }) {
  const { what, rule } = describe(entry);
  return (
    <TableRow>
      <Cell label="When" className="when">
        <time dateTime={entry.at} title={formatDateTime(entry.at)}>
          {formatStamp(entry.at)}
        </time>
      </Cell>
      <Cell label="Where" className="wide">
        <Address value={entry.host || "No host"} className="host" />
        <span className="cell-note">{whereTo(entry)}</span>
      </Cell>
      <Cell label="What for" className="wide">
        {entry.allowed ? null : (
          <span className="refused">
            <CloseIcon size={16} />
            Refused:{" "}
          </span>
        )}
        {what}
        <span className="cell-note">{rule}</span>
        {broken ? <Reasons items={["Doesn't match the entry before it"]} /> : null}
        {entry.allowed && entry.purpose === "other" ? (
          <Reasons items={["Quietpost didn't open this one, so none of its rules applied"]} />
        ) : null}
      </Cell>
    </TableRow>
  );
}

/** The address behind the name, and the port. */
function whereTo({ host, address, port, place, proxy }: ConnectionEntry): string {
  const parts = [address && address !== host ? address : "", `port ${port}`];
  if (proxy) {
    parts.push(`through the proxy ${proxy}`);
  } else if (place === "local-network") {
    parts.push("on your local network");
  } else if (place === "this-computer") {
    parts.push("on this computer");
  }
  return parts.filter(Boolean).join(", ");
}

/** What a connection was for, and the rule that let it through or stopped it. */
function describe({ purpose, allowed, place }: ConnectionEntry): { what: string; rule: string } {
  switch (purpose) {
    case "model":
      if (allowed) {
        return {
          what: "The model server",
          rule: "The one in your settings, and only on this computer or your local network."
        };
      }
      return place === "internet"
        ? { what: "a model server on the internet", rule: "Models may only run here or on your local network." }
        : { what: "not the model server", rule: "Only the one in your settings may be asked." };
    case "mail":
      return allowed
        ? { what: "Your mail server", rule: "The one you named to quietpost sync, and only to read." }
        : { what: "a mail server without encryption", rule: "Only one on this computer may be used without it." };
    case "web-page":
      return allowed
        ? { what: "A web page for the agent", rule: "Only from public addresses." }
        : {
            what: "a web page that isn't on the public internet",
            rule: "A page or a prompt may not reach this computer or your local network."
          };
    case "breach-list":
      return {
        what: allowed ? "The list of known breaches" : "not where the list of breaches is",
        rule: "Only from haveibeenpwned.com, and only when you ask for it."
      };
    case "https-check":
      return {
        what: allowed ? "The check that quietpost doctor --online makes" : "not the site for the HTTPS check",
        rule: "Only to example.com."
      };
    case "traces":
      return {
        what: "Traces and metrics",
        rule: "To the collector in your settings, from then on until Quietpost stopped."
      };
    case "other":
      return { what: "Another part of the program, such as a plugin", rule: "" };
  }
}

type OlderState = "idle" | "busy" | { failed: string };

/** Adds older entries below. It isn't disabled while it loads, which would drop its focus. */
function Older({ record, change }: { record: Record; change: (update: (now: Record) => Record) => void }) {
  const [state, setState] = useState<OlderState>("idle");
  function showOlder() {
    if (state === "busy") {
      return;
    }
    setState("busy");
    api
      .connections(MORE, record.entries.at(-1)?.id)
      .then((older) => {
        setState("idle");
        if (!older.more) {
          // The button goes away, and what comes after the list takes its focus.
          document.getElementById(LIMITS)?.focus({ preventScroll: true });
        }
        change((now) => ({ ...now, entries: [...now.entries, ...older.entries], more: older.more }));
      })
      .catch((error: Error) => setState({ failed: error.message }));
  }
  return (
    <>
      {typeof state === "object" ? (
        <Notice tone="error" role="alert">
          <p>{state.failed}</p>
        </Notice>
      ) : null}
      <Button variant="text" className="show-all" aria-disabled={state === "busy"} onClick={showOlder}>
        Show older connections
      </Button>
    </>
  );
}
