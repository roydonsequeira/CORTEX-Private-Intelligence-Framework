import type { Face } from "./Qutie";
import { Qutie } from "./Qutie";

/** The name, with Qutie as its Q. */
export function Wordmark({ face }: { face: Face }) {
  return (
    <>
      <span className="sr-only">Quietpost</span>
      <span className="wordmark-drawn" aria-hidden="true">
        <Qutie face={face} small />
        uietpost
      </span>
    </>
  );
}
