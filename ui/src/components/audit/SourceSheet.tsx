"use client";

import { useEffect, useState, type ReactNode } from "react";

import { api, ApiError } from "@/lib/api";
import { formatBytes, formatDateTime } from "@/lib/format";
import type { LetterBlock, LetterLink, MailMessage } from "@/lib/mail";
import { useSourceParam } from "@/lib/useSheetParam";

import { Button } from "../Button";
import { Envelope, RawHeaders, RealHost, type Block, type EmailView, type LinkTarget } from "../Envelope";
import { Notice } from "../Notice";
import { Finding, Findings, Sheet, ShownAsText } from "../Sheet";
import { WithCommands } from "../WithCommands";

type Opened =
  | { id: number; state: "ready"; message: MailMessage }
  | { id: number; state: "failed"; error: string };

/** The email a finding comes from: ?source=<number>. */
export function SourceSheet() {
  const { source, close } = useSourceParam();
  const id = source && /^\d{1,15}$/.test(source) ? Number(source) : null;
  const [opened, setOpened] = useState<Opened | null>(null);
  // A link opened the page with the sheet in it: nothing that loads by itself moves.
  const [linked, setLinked] = useState(source);

  useEffect(() => {
    if (id === null) {
      return;
    }
    let current = true;
    api
      .mailMessage(id)
      .then((message) => {
        if (current) setOpened({ id, state: "ready", message });
      })
      .catch((error: Error) => {
        const text =
          error instanceof ApiError
            ? error.message
            : "Quietpost isn't answering. Check that `quietpost serve` is still running.";
        if (current) setOpened({ id, state: "failed", error: text });
      });
    return () => {
      current = false;
    };
  }, [id]);

  // While the sheet closes, it keeps showing what it held.
  const shown = id === null || opened?.id === id ? opened : null;
  return (
    <Sheet
      open={source !== null}
      contentKey={source}
      title={titleOf(shown)}
      instant={source !== null && source === linked}
      onClose={() => {
        setLinked(null);
        close();
      }}
    >
      {shown?.state === "ready" ? <Source key={shown.id} message={shown.message} /> : null}
      {shown?.state === "failed" || (source !== null && id === null) ? (
        <Notice tone="error" role="alert">
          <p>{shown?.state === "failed" ? <WithCommands text={shown.error} /> : "This link doesn't name an email."}</p>
        </Notice>
      ) : null}
    </Sheet>
  );
}

function looksRisky(message: MailMessage): boolean {
  return message.reasons.some((reason) => reason !== "copied-name");
}

function titleOf(opened: Opened | null): ReactNode {
  if (opened?.state !== "ready") {
    return opened ? "This email didn't open" : "Opening the email";
  }
  const { message } = opened;
  if (looksRisky(message)) {
    return "Why this email looks risky";
  }
  return message.from_addr ? (
    <>
      Email from <span className="mono">{message.from_addr}</span>
    </>
  ) : (
    "An email that names no sender"
  );
}

// A very long email is shown in part at first, so the sheet opens at once.
const FIRST_BLOCKS = 80;

function Source({ message }: { message: MailMessage }) {
  const [whole, setWhole] = useState(false);
  const isLong = message.blocks.length > FIRST_BLOCKS * 1.5;
  const blocks = whole || !isLong ? message.blocks : message.blocks.slice(0, FIRST_BLOCKS);
  return (
    <>
      <SourceFindings message={message} />
      <div className="source-letter">
        <ShownAsText>
          {blocks.some((block) => block.kind === "hidden")
            ? " Text in a dashed box is in the email, but a mail app doesn't show it to you."
            : null}
        </ShownAsText>
        <Envelope email={toView(message, blocks)} />
        {message.blocks.length === 0 ? <p className="method">This email has no text.</p> : null}
        {isLong && !whole ? (
          <Button variant="text" onClick={() => setWhole(true)}>
            Show the rest of the email
          </Button>
        ) : null}
        {message.text_truncated ? <p className="method">Only the start of this email was kept: it is very long.</p> : null}
        {message.problems.some((problem) => problem !== "date" && problem !== "charset") ? (
          <p className="method">A part of this email couldn&rsquo;t be read.</p>
        ) : null}
      </div>
      {message.other_links.length > 0 ? (
        <section className="other-links">
          <h3>Links only in the formatted version</h3>
          <p className="method">
            The sender included a plain version, shown above, and a formatted one, which your mail app shows. Only the
            formatted one links to these sites.
          </p>
          <ul>
            {message.other_links.map((link) => (
              <li key={link.address}>
                <RealHost link={toTarget(link)} />
              </li>
            ))}
          </ul>
        </section>
      ) : null}
      <details className="disclosure">
        <summary>Technical details</summary>
        <div className="after-envelope">
          {message.message_id ? (
            <p>
              Message-ID <span className="mono">{message.message_id}</span>
            </p>
          ) : null}
          <p>
            {message.auth_results.length > 0
              ? "What mail servers wrote about the sender, the newest first. Only the first is your own server's."
              : "No mail server wrote a sender check on this email."}
          </p>
        </div>
        {message.auth_results.length > 0 ? <RawHeaders text={message.auth_results.join("\n\n")} /> : null}
      </details>
    </>
  );
}

function SourceFindings({ message }: { message: MailMessage }) {
  const { signals } = message;
  const from = <span className="mono">{message.from_addr.split("@").pop()}</span>;
  const other = <span className="mono">{signals.lookalike_of}</span>;
  const findings: ReactNode[] = message.reasons.map((reason) => {
    switch (reason) {
      case "lookalike-domain":
        return signals.lookalike_of ? (
          <Finding key={reason} title="The domain looks like one you know.">
            {from} isn&rsquo;t {other}, which you get mail from. What differs is marked in the address below.
          </Finding>
        ) : (
          <Finding key={reason} title="The domain mixes letters of two alphabets.">
            {from} can look like another name on screen.
          </Finding>
        );
      case "failed-sender-check":
        return (
          <Finding key={reason} title="It failed the sender check (DMARC).">
            {from} tells mail servers how to recognise its own mail, and this email doesn&rsquo;t match.
          </Finding>
        );
      case "forged-results":
        return (
          <Finding key={reason} title="It arrived with a sender check that your server didn't write.">
            The email already carried a result in your mail server&rsquo;s name. Only the server itself should add one.
          </Finding>
        );
      case "owner-in-name":
        return (
          <Finding key={reason} title="It shows your own address or domain as its name.">
            It came from {from}.
          </Finding>
        );
      case "ai-text":
        return (
          <Finding key={reason} title="It gives orders to an AI assistant.">
            The audit uses no model, so nothing here can follow them.
          </Finding>
        );
      case "copied-name":
        return (
          <Finding key={reason} title="You know this name at another address.">
            {signals.lookalike_of?.includes("@") ? <>You write to {other}. </> : null}
            It can be the same person writing from somewhere else, or someone using the name.
          </Finding>
        );
    }
  });
  const claims = [...linksOf(message.blocks), ...message.other_links].filter((link) => link.claims);
  const first = claims[0];
  if (first) {
    findings.push(
      <Finding key="link" title={claims.length > 1 ? "Some links go somewhere other than they say." : "A link goes somewhere other than it says."}>
        Its text shows <span className="mono">{first.claims}</span>, but it goes to{" "}
        <span className="mono">{first.host || first.address}</span>.
        {looksRisky(message) ? null : " Newsletters do this to count clicks."}
      </Finding>
    );
  }
  if (findings.length === 0 && signals.dmarc === "pass") {
    findings.push(
      <Finding key="pass" ok title="It passed the sender check (DMARC).">
        Your mail server confirmed that {from} sent it. That says who wrote it, not whether it&rsquo;s honest.
      </Finding>
    );
  }
  return findings.length > 0 ? <Findings>{findings}</Findings> : null;
}

function linksOf(blocks: LetterBlock[]): LetterLink[] {
  return blocks.flatMap((block) => [...block.pieces.flatMap((piece) => piece.link ?? []), ...block.links]);
}

function toTarget(link: LetterLink): LinkTarget {
  return { address: link.address, host: link.host, mismatch: link.claims !== "" };
}

function toView(message: MailMessage, letter: LetterBlock[]): EmailView {
  const risky = looksRisky(message);
  const blocks: Block[] = [];
  for (const block of letter) {
    if (block.kind === "image") {
      const image = { name: block.name, host: block.host, links: block.links.map(toTarget) };
      const last = blocks[blocks.length - 1];
      if (last?.kind === "images") {
        last.images.push(image);
      } else {
        blocks.push({ kind: "images", images: [image] });
      }
      continue;
    }
    const content = block.pieces.map((piece) =>
      piece.link ? { kind: "link" as const, text: piece.text, ...toTarget(piece.link) } : piece.text
    );
    if (block.kind === "hidden") {
      blocks.push({ kind: "hidden", content, flagged: risky });
    } else {
      blocks.push({ kind: "text", content, flagged: block.pieces.some((piece) => piece.link?.claims) });
    }
  }
  return {
    from: {
      name: message.from_name || undefined,
      address: message.from_addr || "No address",
      confusable: message.marked,
      flagged: risky
    },
    to: [...message.to, ...message.cc].slice(0, 5).join(", ") || undefined,
    date: message.date ? formatDateTime(message.date) : message.date_raw || "No date",
    subject: message.subject || undefined,
    attachments: message.attachments.map((file) => ({ name: file.name, size: formatBytes(file.size) })),
    blocks
  };
}
