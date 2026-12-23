"use client";

import { Fragment, useId, useState } from "react";

import { cx } from "@/lib/cx";

import { Button } from "./Button";
import { CopyIcon, ImageRemovedIcon, LinkIcon } from "./icons";
import { Address, type Ranges } from "./OutsideText";
import { toast } from "./Toast";

/** A run of an email's text. Strings are the email's own words. */
export type Inline =
  | string
  /** A value the Reader returned, marked where it appears in the text (I5). */
  | { kind: "grounded"; text: string }
  /** A link, shown as text with the site it really goes to (I6). */
  | ({ kind: "link"; text: string } & LinkTarget);

export type LinkTarget = {
  /** The whole address, as the email gives it. */
  address: string;
  /** The site it goes to; "" when it names none, such as a phone number. */
  host: string;
  /** Its text names another site. */
  mismatch?: boolean;
};

export type RemovedImage = { name: string; host: string; links?: LinkTarget[] };

export type Block =
  | { kind: "text"; content: Inline[]; flagged?: boolean }
  /** Text the email hid from its reader, revealed. Red only where it's part of a warning. */
  | { kind: "hidden"; content: Inline[]; flagged?: boolean }
  /** Images Quietpost didn't load, next to each other in the email. */
  | { kind: "images"; images: RemovedImage[] };

/** An email as the envelope shows it: its text only, never its HTML. */
export type EmailView = {
  from: { name?: string; address: string; confusable?: Ranges; flagged?: boolean };
  to?: string;
  /** Formatted for the reader's locale. */
  date: string;
  subject?: string;
  /** Names and sizes of files that came with it. Quietpost keeps nothing else of them. */
  attachments?: Array<{ name: string; size: string }>;
  /** The language the message declares, if any. */
  lang?: string;
  blocks: Block[];
};

// More images in a row than this are counted, not listed.
const MAX_IMAGES = 3;

/** Where a link really goes. Selecting it shows the whole address; nothing opens it. */
export function RealHost({ link }: { link: LinkTarget }) {
  const [open, setOpen] = useState(false);
  const id = useId();
  return (
    <>
      <button
        type="button"
        className="real-host"
        data-mismatch={link.mismatch || undefined}
        aria-expanded={open}
        aria-controls={open ? id : undefined}
        onClick={() => setOpen(!open)}
      >
        <LinkIcon size={14} />
        <span className="real-host-name">
          <span className="sr-only">goes to </span>
          {link.host || link.address}
        </span>
      </button>
      {open ? (
        <span id={id} className="whole-address">
          <span className="whole-address-text">{link.address}</span>
          <Button variant="quiet" icon={CopyIcon} onClick={() => void copy(link.address)}>
            Copy
          </Button>
        </span>
      ) : null}
    </>
  );
}

async function copy(address: string) {
  try {
    await navigator.clipboard.writeText(address);
    toast("Address copied");
  } catch {
    toast("The browser didn't allow copying. Select the address and copy it yourself.");
  }
}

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
        {/* Text that already shows the site it goes to needs no mark. */}
        {part.mismatch || !part.host || !part.text.toLowerCase().includes(part.host) ? (
          <RealHost link={part} />
        ) : null}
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
        <div className={cx("hidden-text", block.flagged && "flagged")}>
          <p dir="auto">
            <span className="sr-only">Hidden in the email: </span>
            <Inlines content={block.content} />
          </p>
        </div>
      );
    case "images":
      return (
        <div className="removed-images">
          {block.images.slice(0, MAX_IMAGES).map((image, index) => (
            <p key={index} dir="auto">
              <span className="removed">
                <ImageRemovedIcon />
                <span className="removed-name">
                  <span className="sr-only">Image not loaded: </span>
                  {[image.name || "Image with no description", image.host].filter(Boolean).join(", ")}
                </span>
              </span>
              {image.links?.map((link, at) => <RealHost key={at} link={link} />)}
            </p>
          ))}
          {block.images.length > MAX_IMAGES ? (
            <p>
              <span className="removed">
                <ImageRemovedIcon />
                {block.images.length - MAX_IMAGES} more images not loaded
              </span>
            </p>
          ) : null}
        </div>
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
        {email.attachments?.length ? (
          <div className="flap-row">
            <dt>Attached</dt>
            <dd>
              <ul className="attached">
                {email.attachments.map((file, index) => (
                  <li key={index}>
                    <span className="attached-name">{file.name || "File with no name"}</span>{" "}
                    <span className="attached-size">{file.size}</span>
                  </li>
                ))}
              </ul>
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
