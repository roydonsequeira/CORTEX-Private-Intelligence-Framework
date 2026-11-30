import type { MouseEventHandler } from "react";

import { EnvelopeIcon } from "./icons";

type PostmarkProps = {
  /** The date of the source email, as shown on the chip: "14 Nov". */
  date: string;
  /** What it opens. Defaults to "Open the email from <date>". */
  label?: string;
  /** The page with the source open, such as "?source=<message id>". */
  href: string;
  onClick?: MouseEventHandler<HTMLAnchorElement>;
};

/** The chip beside a figure that opens the email the figure came from (I5). */
export function Postmark({ date, label, href, onClick }: PostmarkProps) {
  return (
    <a className="postmark" href={href} aria-label={label ?? `Open the email from ${date}`} onClick={onClick}>
      <EnvelopeIcon size={16} />
      {date}
    </a>
  );
}
