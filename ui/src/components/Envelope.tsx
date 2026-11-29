import { Fragment } from "react";

import { cx } from "@/lib/cx";

import { ImageRemovedIcon, LinkIcon } from "./icons";
import { Address, type Ranges } from "./OutsideText";

/** A run of an email's text. Strings are the email's own words. */
export type Inline =
  | string
  /** A value the Reader returned, marked where it appears in the text (I5). */
  | { kind: "grounded"; text: string }
  /** A link, shown as text with the domain it really goes to (I6). */
  | { kind: "link"; text: string; host: string; mismatch?: boolean };

export type Block =
  | { kind: "text"; content: Inline[]; flagged?: boolean }
  /** Text the email hid from its reader, such as white on white, revealed. */
  | { kind: "hidden"; content: Inline[] }
  /** An image Quietpost didn't load: its file name and host. */
  | { kind: "image"; name: string; host: string };

/** An email as the envelope shows it: its text only, never its HTML. */
export type EmailView = {
  from: { name?: string; address: string; confusable?: Ranges; flagged?: boolean };
  to?: string;
  /** Formatted for the reader's locale. */
  date: string;
  subject?: string;
  /** The language the message declares, if any. */
  lang?: string;
  blocks: Block[];
};

function Inlines({ content }: { content: Inline[] }) {
  return content.map((part, index) => {
    if (typeof part === "string") {
      return <Fragment key={index}>{part}</Fragment>;
    }
    if (part.kind === "grounded") {
      return (
        <mark key={index} className="grounded">
          {part.text}
        </mark>
      );
    }
    return (
      <Fragment key={index}>
        <span className="mail-link">{part.text}</span>
        <span className="real-host" data-mismatch={part.mismatch || undefined}>
          <LinkIcon size={14} />
          <span className="real-host-name">
            <span className="sr-only">goes to </span>
            {part.host}
          </span>
        </span>
      </Fragment>
    );
  });
}

function EnvelopeBlock({ block }: { block: Block }) {
  switch (block.kind) {
    case "text":
      return (
        <p dir="auto" className={block.flagged ? "flagged" : undefined}>
          <Inlines content={block.content} />
        </p>
      );
    case "hidden":
      return (
        <div className="hidden-text flagged">
          <p dir="auto">
            <span className="sr-only">Hidden in the email: </span>
            <Inlines content={block.content} />
          </p>
        </div>
      );
    case "image":
      return (
        <p>
          <span className="removed">
            <ImageRemovedIcon />
            <span className="sr-only">Image not loaded: </span>
            {block.name}, {block.host}
          </span>
        </p>
      );
  }
}

/**
 * An email, shown as the sender's text (I6). Everything inside came from the
 * email, apart from the header field names and the dashed marks Quietpost adds
 * where it removed or revealed something. Nothing in it loads or opens.
 */
export function Envelope({ email }: { email: EmailView }) {
  const { from } = email;
  return (
    <article className="envelope" aria-label={`Email from ${from.address}`}>
      <div className="band" />
      <dl className="flap">
        <div className={cx("flap-row", from.flagged && "flagged")}>
          <dt>From</dt>
          <dd>
            {from.name ? <span className="name">{from.name}</span> : null}
            <Address value={from.address} confusable={from.confusable} />
          </dd>
        </div>
        {email.to ? (
          <div className="flap-row">
            <dt>To</dt>
            <dd>
              <Address value={email.to} />
            </dd>
          </div>
        ) : null}
        <div className="flap-row">
          <dt>Date</dt>
          <dd>{email.date}</dd>
        </div>
        {email.subject ? (
          <div className="flap-row">
            <dt>Subject</dt>
            <dd className="subject-line" dir="auto">
              {email.subject}
            </dd>
          </div>
        ) : null}
      </dl>
      <div className="letter" lang={email.lang}>
        {email.blocks.map((block, index) => (
          <EnvelopeBlock key={index} block={block} />
        ))}
      </div>
    </article>
  );
}

/** An email's raw headers, in the band like the rest of its text. */
export function RawHeaders({ text }: { text: string }) {
  return (
    <div className="envelope">
      <div className="band" />
      <pre className="letter raw-headers">{text}</pre>
    </div>
  );
}
