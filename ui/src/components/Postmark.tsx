import type { MouseEventHandler } from "react";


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
      {/* The waves a machine prints beside the date. */}
      <svg className="postmark-waves" viewBox="0 0 22 16" width={22} height={16} aria-hidden="true">
        <path d="M0 3q2.75 -3 5.5 0t5.5 0t5.5 0t5.5 0M0 8q2.75 -3 5.5 0t5.5 0t5.5 0t5.5 0M0 13q2.75 -3 5.5 0t5.5 0t5.5 0t5.500 0" />
      </svg>
      {date}
    </a>
  );
}
