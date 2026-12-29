import type { CSSProperties, ReactNode } from "react";

import { formatNumber } from "@/lib/format";

/** The ink a finding is printed in, on its stamp and on its section. */
export type Spot = "clay" | "sage" | "honey" | "blush" | "heather";

type StampProps = {
  spot: Spot;
  /** The section that has the details. */
  href: string;
  /** null while it is being counted, and when it couldn't be. */
  value: number | null;
  /** Two stamps wide, with the picture beside the count. */
  wide?: boolean;
  /** Goes on from the count: "people are waiting on you". Or why there is no count. */
  caption: string;
  /** What is counted, drawn: see art.tsx. */
  children?: ReactNode;
};

/** How wide a count is in the display face, in em. Its 0 is a full circle, and its 1 a stroke. */
function emsOf(number: string): number {
  const each = (sign: string) => (sign === "0" ? 1.09 : sign === "1" ? 0.46 : /\p{Nd}/u.test(sign) ? 0.71 : 0.36);
  return [...number].reduce((sum, sign) => sum + each(sign), 0);
}

/** A count wider than this, in em, can be smaller than 24 px on a screen of 320 px. */
const LONG = 4;

/**
 * A count on a postage stamp: the number is its face value, and the picture is drawn
 * from what was counted. It leads to the section with the details.
 */
export function Stamp({ spot, href, value, wide, caption, children }: StampProps) {
  const number = value === null ? "" : formatNumber(value);
  const ems = emsOf(number);
  return (
    <a
      className="stamp"
      data-spot={spot}
      data-wide={wide || undefined}
      data-blank={value === null || undefined}
      href={href}
    >
      <span className="stamp-paper">
        <span className="stamp-print">
          {value === null ? null : <span className="stamp-art">{children}</span>}
          <span className="stamp-words">
            {number ? (
              <span
                className="stamp-value"
                data-comma={number.includes(",") || undefined}
                data-long={ems > LONG || undefined}
                style={{ "--ems": ems } as CSSProperties}
              >
                {number}
              </span>
            ) : null}{" "}
            <span className="stamp-caption">{caption}</span>
          </span>
        </span>
      </span>
    </a>
  );
}

/** Stamps in one sheet, joined at their perforations. */
export function StampSheet({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="stamp-sheet" role="group" aria-label={label}>
      {children}
    </div>
  );
}
