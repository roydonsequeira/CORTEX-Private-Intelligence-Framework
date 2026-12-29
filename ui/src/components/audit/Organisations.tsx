"use client";

import { useState } from "react";

import { api } from "@/lib/api";
import { recheckConnections } from "@/lib/connections";
import { formatCompact, formatDay, formatMonth, formatNumber } from "@/lib/format";
import type { Breach, BreachList, Evidence, Organisation, Organisations } from "@/lib/mail";
import { count } from "@/lib/turns";
import type { Loaded } from "@/lib/useSection";

import { MOST, Seeds } from "../art";
import { Button } from "../Button";
import { WarningIcon } from "../icons";
import { Notice } from "../Notice";
import { Cell, HeaderCell, Table, TableBody, TableHead, TableRow } from "../Table";
import { toast } from "../Toast";
import { WithCommands } from "../WithCommands";
import { AuditSection, Nothing, Shown, SourceMark } from "./parts";

const SHOWS: Record<Evidence, string> = {
  account: "An account",
  purchase: "A purchase",
  mailing: "A mailing list",
  notice: "Automatic mail"
};
const MAX_KINDS = 6;
const list = new Intl.ListFormat(undefined, { type: "conjunction" });

/** What the picture needs of each organisation. */
export function seedsOf(organisations: Organisation[]) {
  return organisations.map((o) => ({ messages: o.messages, breached: o.breaches.length > 0 }));
}

/** Organisations that have your address, and the known breaches of each. */
export function OrganisationsSection({ loaded }: { loaded: Loaded<Organisations> }) {
  return (
    <AuditSection
      id="organisations"
      title="Who has your data"
      spot="green"
      loaded={loaded}
      intro={({ breach_list }) => (
        <p className="method">
          Organisations that write to you, by domain. Welcome, sign-in, password and receipt emails show that you have an
          account or bought something there.
          {breach_list ? (
            <> A known breach means that the organisation was breached. It doesn&rsquo;t say that you were in it.</>
          ) : null}
        </p>
      )}
      picture={({ organisations }) =>
        organisations.length > 0
          ? {
              art: <Seeds items={seedsOf(organisations)} />,
              legend: (
                <>
                  Each dot is one organisation{organisations.length > MOST.dots ? `, for ${MOST.dots} of them` : ""}.
                  The more it writes to you, the larger the dot.{" "}
                  {organisations.some((o) => o.breaches.length > 0) ? "A burst is one with a known breach." : null}
                </>
              )
            }
          : null
      }
    >
      {({ organisations, breach_list }) => {
        const breached = organisations.filter((o) => o.breaches.length > 0);
        const others = organisations.filter((o) => o.breaches.length === 0);
        return (
          <>
            {organisations.length === 0 ? <Nothing>No organisation has written to you in this mailbox.</Nothing> : null}
            {organisations.length > 0 && !breach_list ? <CheckBreaches onSaved={loaded.refresh} /> : null}
            {breached.length > 0 ? (
              <Shown items={breached} what="with a known breach">
                {(shown) => <OrganisationTable caption="Organisations with a known breach" items={shown} breaches />}
              </Shown>
            ) : null}
            {organisations.length > 0 && breach_list ? (
              <ListSource breachList={breach_list} none={breached.length === 0} onSaved={loaded.refresh} />
            ) : null}
            {others.length > 0 ? (
              <div className="subsection">
                {breach_list ? <h3 className="sub-title">With no known breach</h3> : null}
                <Shown items={others} what="organisations">
                  {(shown) => (
                    <OrganisationTable
                      caption={breach_list ? "Organisations with no known breach" : "Organisations that write to you"}
                      items={shown}
                    />
                  )}
                </Shown>
              </div>
            ) : null}
          </>
        );
      }}
    </AuditSection>
  );
}

function OrganisationTable({
  caption,
  items,
  breaches = false
}: {
  caption: string;
  items: Organisation[];
  breaches?: boolean;
}) {
  return (
    <Table caption={caption} className={breaches ? "breach-table" : "organisation-table"}>
      <TableHead>
        <HeaderCell>Organisation</HeaderCell>
        <HeaderCell>What shows it</HeaderCell>
        {breaches ? <HeaderCell>Known breach</HeaderCell> : <HeaderCell className="amount">Emails</HeaderCell>}
        <HeaderCell className="src">Source</HeaderCell>
      </TableHead>
      <TableBody>
        {items.map((item) => (
          <TableRow key={item.domain}>
            {/* The name in the email is the sender's word; the domain is what Quietpost checked. */}
            <Cell>
              <span className="organisation">{item.domain}</span>
            </Cell>
            <Cell className={breaches ? "wide" : undefined}>
              {SHOWS[item.evidence[0]]}, first email {formatMonth(item.first)}
            </Cell>
            {breaches ? (
              <Cell className="wide">
                <ul className="breaches">
                  {item.breaches.map((breach) => (
                    <BreachLine key={breach.title} breach={breach} />
                  ))}
                </ul>
              </Cell>
            ) : (
              <Cell className="amount" label="Emails">
                {formatNumber(item.messages)}
              </Cell>
            )}
            <Cell className="src">
              <SourceMark id={item.message_id} date={item.last} />
            </Cell>
          </TableRow>
        ))}
      </TableBody>
    </Table>
  );
}

function BreachLine({ breach }: { breach: Breach }) {
  const kinds = breach.data.map((kind) => kind.toLowerCase());
  const more = kinds.length - MAX_KINDS;
  const named = more > 1 ? [...kinds.slice(0, MAX_KINDS), `${more} more kinds of data`] : kinds;
  const notes = [
    breach.known_before ? "" : "It was before the first email you have from them.",
    breach.verified ? "" : "Not confirmed."
  ].filter(Boolean);
  return (
    <li className="breach">
      <WarningIcon />
      <div>
        <p>
          <span className="flag-text">
            {breach.title}, {formatMonth(breach.breached)}:
          </span>{" "}
          {named.length > 0 ? list.format(named) : "kinds of data not listed"}
        </p>
        <p className="cell-note">
          {formatCompact(breach.accounts)} accounts. {notes.join(" ")}
        </p>
      </div>
    </li>
  );
}

/** Where the breach list comes from. Its licence asks for the name and the link. */
function ListSource({
  breachList,
  none,
  onSaved
}: {
  breachList: BreachList;
  none: boolean;
  onSaved: () => void;
}) {
  const [state, download] = useDownload(onSaved);
  const found = none ? "None of them is on the breach list. " : "";
  if (!breachList.source || !breachList.source_url) {
    return <p className="list-source">{found}The breaches in the demo are made up, like its emails.</p>;
  }
  return (
    <div className="list-source">
      <p>
        {found}Matched on this computer against the {formatNumber(breachList.entries)} breaches on the list of{" "}
        <a href={breachList.source_url} target="_blank" rel="noreferrer">
          {breachList.source}
        </a>{" "}
        (CC BY 4.0), saved on {formatDay(breachList.saved_at)}.
      </p>
      <Button variant="text" disabled={state === "busy"} onClick={download}>
        {state === "busy" ? "Downloading the list" : "Download the newest list"}
      </Button>
      {typeof state === "object" ? <DownloadFailed message={state.failed} /> : null}
    </div>
  );
}

/**
 * The offer to download the breach list. It is an approval (I8): it says what is sent
 * and to whom, and nothing is sent before the click.
 */
function CheckBreaches({ onSaved }: { onSaved: () => void }) {
  const [state, download] = useDownload(onSaved);
  return (
    <>
      <Notice
        actions={
          <Button disabled={state === "busy"} onClick={download}>
            {state === "busy" ? "Downloading the list" : "Download the breach list"}
          </Button>
        }
      >
        <p>
          <strong>Were any of them breached?</strong> Quietpost can check them against the public list of{" "}
          <a href="https://haveibeenpwned.com/" target="_blank" rel="noreferrer">
            Have I Been Pwned
          </a>
          . It sends this one request, with nothing from your mail in it, and does the matching on this computer:
        </p>
        <p className="mono">GET https://haveibeenpwned.com/api/v3/breaches</p>
      </Notice>
      {typeof state === "object" ? <DownloadFailed message={state.failed} /> : null}
    </>
  );
}

function DownloadFailed({ message }: { message: string }) {
  return (
    <Notice tone="error" role="alert">
      <p>
        <WithCommands text={message} />
      </p>
    </Notice>
  );
}

type DownloadState = "idle" | "busy" | { failed: string };

function useDownload(onSaved: () => void): [DownloadState, () => void] {
  const [state, setState] = useState<DownloadState>("idle");
  function download() {
    setState("busy");
    api
      .downloadBreachList()
      .then((saved) => {
        setState("idle");
        toast(`Saved a list of ${count(saved.entries, "breach", "breaches")}`);
        // The offer goes away, and the button that had focus with it.
        document.getElementById("organisations-title")?.focus({ preventScroll: true });
        onSaved();
      })
      .catch((error: Error) => setState({ failed: error.message }))
      // Either way, a connection may have left this computer.
      .finally(recheckConnections);
  }
  return [state, download];
}
