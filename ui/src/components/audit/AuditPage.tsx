"use client";

import { Suspense } from "react";

import { api } from "@/lib/api";
import { formatDate, formatNumber, formatPercent, formatWhen } from "@/lib/format";
import type { Mailbox, Newsletters, Organisations, Risky, Waiting } from "@/lib/mail";
import { recheckMailbox, useMailbox } from "@/lib/mailbox";
import { count } from "@/lib/turns";
import { useSection, type Loaded } from "@/lib/useSection";

import { Piles, Rays, Rings, Seeds } from "../art";
import { Button } from "../Button";
import { Cancel } from "../Cancel";
import { Hero } from "../Hero";
import { CopyIcon } from "../icons";
import { Notice } from "../Notice";
import { Progress } from "../Progress";
import { Stamp, StampSheet } from "../Stamp";
import { toast } from "../Toast";
import { NewslettersSection } from "./Newsletters";
import { OrganisationsSection, seedsOf } from "./Organisations";
import { RiskySection } from "./Risky";
import { SourceSheet } from "./SourceSheet";
import { peopleIn, WaitingSection, waitingOnYou } from "./Waiting";

/** The audit that needs no model: who is waiting, who has your data, what to leave, whom to doubt. */
export function AuditPage() {
  const status = useMailbox();
  const mailbox = status.state === "known" ? status.mailbox : null;
  const ready = mailbox?.state === "ready";
  const stamp = ready ? `${mailbox.file} ${mailbox.read_at} ${mailbox.messages}` : null;
  const waiting = useSection(api.waiting, stamp);
  const organisations = useSection(api.organisations, stamp);
  const newsletters = useSection(api.newsletters, stamp);
  const risky = useSection(api.risky, stamp);
  const states = [waiting, organisations, newsletters, risky].map((part) => part.section.state);
  const finished = !states.includes("loading");

  return (
    <main id="main" tabIndex={-1} className="page audit-page">
      <Hero
        title="Audit"
        aside={
          // Struck only on an audit that is complete.
          ready && mailbox.read_at && states.every((state) => state === "ready") ? (
            <Cancel date={mailbox.read_at} above="Read on this computer" below="with no model" />
          ) : null
        }
        stamps={
          ready ? (
            <StampSheet label="What the audit found">
              <WaitingStamp loaded={waiting} />
              <OrganisationsStamp loaded={organisations} />
              <NewslettersStamp loaded={newsletters} />
              <RiskyStamp loaded={risky} />
            </StampSheet>
          ) : null
        }
      >
        {ready ? <About mailbox={mailbox} /> : null}
      </Hero>
      <div className="page-body">
        {status.state === "unreachable" ? (
          <Notice tone="error" role="alert" actions={<Button onClick={recheckMailbox}>Try again</Button>}>
            <p>
              Quietpost isn&rsquo;t answering. Check that <span className="mono">quietpost serve</span> is still
              running.
            </p>
          </Notice>
        ) : null}
        {mailbox?.state === "empty" ? <NoMail /> : null}
        {mailbox?.state === "reading" ? (
          <Reading mailbox={mailbox} stalled={status.state === "known" && status.stalled} />
        ) : null}
        {ready ? (
          <>
            <p className="sr-only" role="status">
              {finished ? "The audit is finished." : ""}
            </p>
            <WaitingSection loaded={waiting} />
            <OrganisationsSection loaded={organisations} />
            <NewslettersSection loaded={newsletters} />
            <RiskySection loaded={risky} />
          </>
        ) : null}
      </div>
      <Suspense fallback={null}>
        <SourceSheet />
      </Suspense>
    </main>
  );
}

function About({ mailbox }: { mailbox: Mailbox }) {
  const span =
    mailbox.first && mailbox.last ? ` from ${formatDate(mailbox.first)} to ${formatDate(mailbox.last)}` : "";
  const read = mailbox.read_at ? formatWhen(mailbox.read_at) : "";
  return mailbox.demo ? (
    <p className="method">
      Demo mailbox: {formatNumber(mailbox.messages)} made-up emails, none of them real,{span}. To audit your own mail,
      stop the demo and run <span className="mono">quietpost sync</span> or{" "}
      <span className="mono">quietpost import</span>.
    </p>
  ) : (
    <p className="method">
      {count(mailbox.messages, "email", "emails")}
      {span}, read on this computer {read} from <span className="mono">{mailbox.file}</span>.
      {mailbox.skipped > 0 ? ` ${count(mailbox.skipped, "email was", "emails were")} too large to read.` : null}
    </p>
  );
}

/** What a stamp says while its part is counted, and when that failed. */
function unknown(state: "loading" | "failed", counting: string): { value: null; caption: string } {
  return { value: null, caption: state === "failed" ? "This part didn't finish" : counting };
}

function WaitingStamp({ loaded }: { loaded: Loaded<Waiting> }) {
  const base = { spot: "tomato", href: "#waiting" } as const;
  if (loaded.section.state !== "ready") {
    return <Stamp {...base} {...unknown(loaded.section.state, "Looking for people who wait")} />;
  }
  const known = waitingOnYou(loaded.section.data);
  const people = peopleIn(known);
  const longest = Math.max(0, ...known.map((entry) => entry.days));
  const wait = longest > 0 ? `, ${people > 1 ? "the longest " : ""}for ${count(longest, "day", "days")}` : "";
  return (
    <Stamp {...base} value={people} caption={`${people === 1 ? "person is" : "people are"} waiting on you${wait}`}>
      <Rays days={known.map((entry) => entry.days)} />
    </Stamp>
  );
}

function OrganisationsStamp({ loaded }: { loaded: Loaded<Organisations> }) {
  const base = { spot: "green", href: "#organisations" } as const;
  if (loaded.section.state !== "ready") {
    return <Stamp {...base} {...unknown(loaded.section.state, "Looking for who has your address")} />;
  }
  const all = loaded.section.data.organisations;
  const breached = all.filter((o) => o.breaches.length > 0).length;
  const had = breached ? `, ${formatNumber(breached)} had a known breach` : "";
  return (
    <Stamp
      {...base}
      value={all.length}
      caption={`${all.length === 1 ? "organisation has" : "organisations have"} your address${had}`}
    >
      <Seeds items={seedsOf(all)} />
    </Stamp>
  );
}

function NewslettersStamp({ loaded }: { loaded: Loaded<Newsletters> }) {
  const base = { spot: "gold", href: "#newsletters" } as const;
  if (loaded.section.state !== "ready") {
    return <Stamp {...base} {...unknown(loaded.section.state, "Looking for newsletters you never open")} />;
  }
  const { lists, opens_known, never_opened } = loaded.section.data;
  if (!opens_known) {
    // Nothing says which were opened, so the count is of the lists.
    return (
      <Stamp {...base} value={lists} caption={`mailing ${lists === 1 ? "list writes" : "lists write"} to you`}>
        <Piles sizes={Array.from({ length: lists }, () => 1)} />
      </Stamp>
    );
  }
  return (
    <Stamp
      {...base}
      value={never_opened.length}
      caption={`${never_opened.length === 1 ? "newsletter" : "newsletters"} you never open`}
    >
      <Piles sizes={never_opened.map((item) => item.messages)} />
    </Stamp>
  );
}

function RiskyStamp({ loaded }: { loaded: Loaded<Risky> }) {
  const base = { spot: "pink", href: "#risky" } as const;
  if (loaded.section.state !== "ready") {
    return <Stamp {...base} {...unknown(loaded.section.state, "Checking who really sent it")} />;
  }
  const senders = loaded.section.data.senders.length;
  return (
    <Stamp {...base} value={senders} caption={`${senders === 1 ? "sender looks" : "senders look"} risky`}>
      <Rings count={senders} />
    </Stamp>
  );
}

function Reading({ mailbox, stalled }: { mailbox: Mailbox; stalled: boolean }) {
  const share = formatPercent(mailbox.read_bytes, mailbox.total_bytes);
  const online = mailbox.kind === "server";
  return (
    <section className="panel reading" aria-label="Reading your mail">
      <Progress
        name="Reading your mail"
        value={mailbox.read_bytes}
        max={mailbox.total_bytes}
        label={`Read ${count(mailbox.messages, "email", "emails")}, ${share} of the ${online ? "mailbox" : "file"}`}
      />
      {stalled ? (
        <Notice role="status">
          <p>
            Nothing has been read since {mailbox.read_at ? formatWhen(mailbox.read_at).replace(/^today at /, "") : "a while ago"}.
            If the {online ? "sync" : "import"} was stopped, run the same command again: it goes on from there.
          </p>
        </Notice>
      ) : (
        <p className="method">
          The audit appears here when the whole {online ? "mailbox" : "file"} has been read.
        </p>
      )}
    </section>
  );
}

function NoMail() {
  return (
    <section className="panel start" aria-labelledby="start-title">
      <h2 id="start-title" className="section-title">
        No mail has been read yet
      </h2>
      <p>
        The audit shows who is waiting for an answer, which organisations have your address, which newsletters you never
        open, and which senders look risky. It works on a copy of your mail on this computer. There are two ways to make
        one.
      </p>
      <div className="subsection">
        <h3 className="sub-title">Read your mailbox from its server</h3>
        <p>
          For Gmail, make an{" "}
          <a href="https://myaccount.google.com/apppasswords" target="_blank" rel="noreferrer">
            app password
          </a>{" "}
          first. Then run this in a terminal, with your own address. It asks for that password.
        </p>
        <Command text="quietpost sync you@gmail.com" />
        <p className="method">
          It reads the last 12 months and changes nothing in your mailbox. For another provider, add{" "}
          <span className="mono whitespace-nowrap">--server</span> and the name of its mail server.
        </p>
      </div>
      <div className="subsection">
        <h3 className="sub-title">Or read a file that Google makes for you</h3>
        <ol className="start-steps">
          <li>
            At{" "}
            <a href="https://takeout.google.com/" target="_blank" rel="noreferrer">
              takeout.google.com
            </a>
            , choose only Mail. Google sends you an archive, which can take hours.
          </li>
          <li>Unpack the archive. The file you need ends in .mbox.</li>
          <li>
            <span>Run this in a terminal, with the path of that file:</span>
            <Command text='quietpost import "All mail Including Spam and Trash.mbox"' />
          </li>
        </ol>
        <p className="method">Quietpost doesn&rsquo;t change the file, and sends nothing in it anywhere.</p>
      </div>
      <div className="subsection">
        <h3 className="sub-title">Look at it first with made-up mail</h3>
        <Command text="quietpost demo" />
      </div>
    </section>
  );
}

/** A command to run, with a button that copies it. */
function Command({ text }: { text: string }) {
  async function copy() {
    try {
      await navigator.clipboard.writeText(text);
      toast("Command copied");
    } catch {
      toast("The browser didn't allow copying. Select the command and copy it yourself.");
    }
  }
  return (
    <div className="command">
      <code>{text}</code>
      <Button variant="quiet" icon={CopyIcon} onClick={() => void copy()} aria-label={`Copy the command ${text}`}>
        Copy
      </Button>
    </div>
  );
}
