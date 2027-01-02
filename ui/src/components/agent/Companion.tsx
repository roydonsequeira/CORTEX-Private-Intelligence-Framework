"use client";

import { useEffect, useRef, useState, type MouseEvent, type Ref } from "react";

import { Qutie, type Face } from "../Qutie";

/** How long a pat lasts, in ms. */
const PAT = 900;

type CompanionProps = {
  ref?: Ref<HTMLDivElement>;
  face: Face;
  /** What it is doing, in words that come from events. null before a model was asked for. */
  says: string | null;
};

/** Qutie on the edge of the message box, saying what it is doing. */
export function Companion({ ref, face, says }: CompanionProps) {
  const [patted, setPatted] = useState(false);
  const timer = useRef<number | undefined>(undefined);
  useEffect(() => () => window.clearTimeout(timer.current), []);

  function pat(event: MouseEvent) {
    // The message box keeps the focus.
    event.preventDefault();
    window.clearTimeout(timer.current);
    setPatted(true);
    timer.current = window.setTimeout(() => setPatted(false), PAT);
  }

  return (
    <div ref={ref} className="companion" data-face={face}>
      {says ? (
        <p className="companion-says">
          <span>{says}</span>
        </p>
      ) : null}
      {/* A pat does nothing but please, so it isn't offered as a control. */}
      <span className="companion-seat" onMouseDown={pat}>
        <Qutie face={face} sitting patted={patted} />
      </span>
    </div>
  );
}
