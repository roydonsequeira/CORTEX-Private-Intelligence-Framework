import type { CSSProperties } from "react";

type ProgressProps = {
  value: number;
  max: number;
  /** What is in progress, for screen readers: "Reading the demo mailbox". */
  name: string;
  /** The count in words, shown beside the bar: "Read 4,120 of 8,412 emails". */
  label: string;
};

/** A determinate bar with its count in words. Nothing with a count gets a spinner. */
export function Progress({ value, max, name, label }: ProgressProps) {
  const ratio = max > 0 ? Math.min(1, Math.max(0, value / max)) : 0;
  return (
    <div className="progress">
      <div
        className="progress-track"
        role="progressbar"
        aria-label={name}
        aria-valuemin={0}
        aria-valuemax={max}
        aria-valuenow={value}
        aria-valuetext={label}
      >
        <span className="progress-fill" style={{ "--progress": ratio } as CSSProperties} />
      </div>
      <p className="progress-label" aria-hidden="true">
        {label}
      </p>
    </div>
  );
}
