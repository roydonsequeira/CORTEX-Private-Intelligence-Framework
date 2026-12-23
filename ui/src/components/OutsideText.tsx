import { Fragment, type ReactNode } from "react";

import { cx } from "@/lib/cx";

import { WarningIcon } from "./icons";

/** Character ranges, as [start, end) offsets into a string. */
export type Ranges = ReadonlyArray<readonly [number, number]>;

type AddressProps = {
  value: string;
  /** Characters that make the address look like another one, such as 1 for l. */
  confusable?: Ranges;
  className?: string;
};

/** An address, domain or URL: a string someone checks character by character. */
export function Address({ value, confusable = [], className }: AddressProps) {
  const parts: ReactNode[] = [];
  let at = 0;
  for (const [start, end] of [...confusable].sort((a, b) => a[0] - b[0])) {
    const from = Math.max(start, at);
    const to = Math.min(end, value.length);
    if (to <= from) {
      continue;
    }
    if (from > at) {
      parts.push(<Fragment key={`t${at}`}>{value.slice(at, from)}</Fragment>);
    }
    parts.push(
      <mark key={`m${from}`} className="confusable">
        {value.slice(from, to)}
      </mark>
    );
    at = to;
  }
  if (at < value.length) {
    parts.push(<Fragment key={`t${at}`}>{value.slice(at)}</Fragment>);
  }
  return <span className={cx("addr", className)}>{parts}</span>;
}

type OutsideTextProps = {
  /** The sender's name, as the email gives it. */
  name?: string;
  address: string;
  confusable?: Ranges;
  subject?: string;
  /** A sentence of the email, in the sender's words. */
  quote?: string;
};

/**
 * A sender and subject in a list. Whoever sent the email wrote these, so they
 * sit in the band and never in one of Quietpost's sentences (I6).
 */
export function OutsideText({ name, address, confusable, subject, quote }: OutsideTextProps) {
  return (
    <div className="from">
      <p className="sender">
        {name ? <span className="name">{name}</span> : null}
        <Address value={address} confusable={confusable} />
      </p>
      {subject ? (
        <p className="subject" dir="auto">
          {subject}
        </p>
      ) : null}
      {quote ? (
        <blockquote className="quote" dir="auto">
          {quote}
        </blockquote>
      ) : null}
    </div>
  );
}

/** Why Quietpost flagged a row, in its own words. Red, with an icon and words. */
export function Reasons({ items }: { items: ReactNode[] }) {
  return (
    <ul className="reasons">
      {items.map((item, index) => (
        <li key={index} className="reason">
          <WarningIcon />
          <span>{item}</span>
        </li>
      ))}
    </ul>
  );
}
