"use client";

import { Fragment, Suspense, type ReactNode } from "react";

import { api } from "@/lib/api";
import { formatDate, formatNumber, formatPercent, formatWhen } from "@/lib/format";
import type { Mailbox } from "@/lib/mail";
import { recheckMailbox, useMailbox } from "@/lib/mailbox";
import { count } from "@/lib/turns";
import { useSection } from "@/lib/useSection";

import { Button } from "../Button";
import { CopyIcon } from "../icons";
import { Notice } from "../Notice";
import { Progress } from "../Progress";
import { toast } from "../Toast";
import { NewslettersSection } from "./Newsletters";
import { OrganisationsSection } from "./Organisations";
import { RiskySection } from "./Risky";
import { SourceSheet } from "./SourceSheet";
import { peopleIn, WaitingSection, waitingOnYou } from "./Waiting";

/** The audit that needs no model: who is waiting, who has your data, what to leave, whom to doubt. */
export function AuditPage() {
  const status = useMailbox();
  const mailbox = status.state === "known" ? status.mailbox : null;
  return (
    <main id="main" tabIndex={-1} className="page audit-page">
      <header className="page-head">
        <h1 className="page-title" tabIndex={-1}>
          Audit
        </h1>
        {mailbox?.state === "ready" ? <About mailbox={mailbox} /> : null}
      </header>
      {status.state === "unreachable" ? (
        <Notice tone="error" role="alert" actions={<Button onClick={recheckMailbox}>Try again</Button>}>
          <p>
            Quietpost isn&rsquo;t answering. Check that <span className="mono">quietpost serve</span> is still running.
          </p>
        </Notice>
      ) : null}
      {mailbox?.state === "empty" ? <NoMail /> : null}
      {mailbox?.state === "reading" ? (
        <Reading mailbox={mailbox} stalled={status.state === "known" && status.stalled} />
      ) : null}
      {mailbox?.state === "ready" ? <Results mailbox={mailbox} /> : null}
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

function Results({ mailbox }: { mailbox: Mailbox }) {
  const stamp = `${mailbox.file} ${mailbox.read_at} ${mailbox.messages}`;
  const waiting = useSection(api.waiting, stamp);
  const organisations = useSection(api.organisations, stamp);
  const newsletters = useSection(api.newsletters, stamp);
  const risky = useSection(api.risky, stamp);

  const counts: Array<{ key: string; text: ReactNode }> = [];
  if (waiting.section.state === "ready") {
    const known = waitingOnYou(waiting.section.data);
    const people = peopleIn(known);
    const longest = Math.max(0, ...known.map((entry) => entry.days));
    counts.push({
      key: "waiting",
      text: people ? (
        <>
          <a href="#waiting">{count(people, "person is waiting", "people are waiting")} on you</a>
          {longest > 0 ? `, ${people > 1 ? "the longest " : ""}for ${count(longest, "day", "days")}` : null}.
        </>
      ) : (
        <>Nobody is waiting on you.</>
      )
    });
  }
  if (organisations.section.state === "ready") {
    const all = organisations.section.data.organisations;
    const breached = all.filter((o) => o.breaches.length > 0).length;
    counts.push({
      key: "organisations",
      text: (
        <>
          <a href="#organisations">{count(all.length, "organisation has", "organisations have")} your address</a>
          {breached ? `, and ${formatNumber(breached)} of them had a known breach` : null}.
        </>
      )
    });
  }
  if (newsletters.section.state === "ready" && newsletters.section.data.opens_known) {
    const unopened = newsletters.section.data.never_opened.length;
    counts.push({
      key: "newsletters",
      text: unopened ? (
        <>
          You never open <a href="#newsletters">{count(unopened, "newsletter", "newsletters")}</a>.
        </>
      ) : (
        <>You open every newsletter you get.</>
      )
    });
  }
  if (risky.section.state === "ready") {
    const senders = risky.section.data.senders.length;
    counts.push({
      key: "risky",
      text: senders ? (
        <>
          <a href="#risky">{count(senders, "sender looks", "senders look")} risky</a>.
        </>
      ) : (
        <>No sender looks risky.</>
      )
    });
  }
  const finished = [waiting, organisations, newsletters, risky].every((s) => s.section.state !== "loading");

  return (
    <>
      <p className="lead">
        {counts.map(({ key, text }) => (
          <Fragment key={key}>{text} </Fragment>
        ))}
      </p>
      <p className="sr-only" role="status">
        {finished ? "The audit is finished." : ""}
      </p>
      <WaitingSection loaded={waiting} />
      <OrganisationsSection loaded={organisations} />
      <NewslettersSection loaded={newsletters} />
      <RiskySection loaded={risky} />
    </>
  );
}

function Reading({ mailbox, stalled }: { mailbox: Mailbox; stalled: boolean }) {
  const share = formatPercent(mailbox.read_bytes, mailbox.total_bytes);
  const online = mailbox.kind === "server";
  return (
    <section className="page-section reading" aria-label="Reading your mail">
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
    <section className="page-section start" aria-labelledby="start-title">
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
