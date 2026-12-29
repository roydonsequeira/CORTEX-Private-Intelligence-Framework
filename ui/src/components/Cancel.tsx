import { useId } from "react";

import { formatPostmark } from "@/lib/format";

const WAVES = Array.from({ length: 6 }, (_, row) => {
  const start = `M0 ${38 + row * 20}`;
  return start + "q12.5 -13 25 0t25 0".repeat(5);
}).join("");

type CancelProps = {
  /** The day in the middle. */
  date: string;
  /** Around the top, and around the bottom. */
  above: string;
  below: string;
};

/**
 * A postmark, struck when a page's results are complete. The page says the same in
 * words, so it is hidden from screen readers.
 */
export function Cancel({ date, above, below }: CancelProps) {
  const id = useId();
  const { day, year } = formatPostmark(date);
  return (
    <svg className="cancel" viewBox="0 0 430 176" aria-hidden="true">
      <path className="cancel-line" d={WAVES} />
      <circle className="cancel-line" cx={342} cy={88} r={82} />
      <circle className="cancel-line" cx={342} cy={88} r={55} strokeWidth={2} />
      <path id={`${id}a`} fill="none" d="M278 88a64 64 0 1 1 128 0" />
      <path id={`${id}b`} fill="none" d="M267 88a75 75 0 0 0 150 0" />
      <text className="cancel-text">
        <textPath href={`#${id}a`} startOffset="50%">
          {above}
        </textPath>
      </text>
      <text className="cancel-text">
        <textPath href={`#${id}b`} startOffset="50%">
          {below}
        </textPath>
      </text>
      <text className="cancel-day" x={342} y={87}>
        {day}
      </text>
      <text className="cancel-year" x={342} y={113}>
        {year}
      </text>
    </svg>
  );
}
