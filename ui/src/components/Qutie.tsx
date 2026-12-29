import { cx } from "@/lib/cx";

/** What Qutie's face can say. lib/face.ts works it out from events, never from text. */
export type Face = "ready" | "working" | "stopped" | "asleep";

const TAILS: Record<Face, string> = {
  ready: "M65 66C70 75 78 83 89 78",
  working: "M65 66C70 75 78 83 89 78",
  stopped: "M65 66C70 73 72 81 69 90",
  // Lying down, but still on the right: curled up on the left it would be a g.
  asleep: "M63 68C69 80 80 87 93 86"
};

type QutieProps = {
  face: Face;
  /** 24 px and below: thicker lines and larger eyes. */
  small?: boolean;
  className?: string;
};

/**
 * Qutie, the agent in Quietpost: the letter Q, with a face. It is hidden from screen
 * readers: the shell and the agent's page say in words what the face shows (lib/face.ts).
 */
export function Qutie({ face, small = false, className }: QutieProps) {
  return (
    <svg className={cx("qutie", className)} viewBox="6 7 88 88" data-face={face} aria-hidden="true">
      <path className="qutie-body" d={TAILS[face]} strokeWidth={small ? 11 : 9} />
      <circle className="qutie-body qutie-head" cx={44} cy={45} r={30} strokeWidth={small ? 11 : 9} />
      <Eyes face={face} small={small} />
    </svg>
  );
}

function Eyes({ face, small }: { face: Face; small: boolean }) {
  const gap = small ? 21 : 22;
  const stroke = small ? 6 : 5;
  const eyes = [44 - gap / 2, 44 + gap / 2];
  if (face === "asleep") {
    return eyes.map((x) => <path key={x} className="qutie-lid" d={`M${x - 6} 48q6 7.5 12 0`} strokeWidth={stroke} />);
  }
  if (face === "stopped") {
    return eyes.map((x) => <path key={x} className="qutie-lid" d={`M${x - 5} 49h10`} strokeWidth={stroke} />);
  }
  // Working, it looks at its tail.
  const [dx, dy] = face === "working" ? [5, 4] : [0, 0];
  return eyes.map((x) => (
    <g key={x}>
      <ellipse className="qutie-eye" cx={x + dx} cy={48 + dy} rx={small ? 5.5 : 5.25} ry={small ? 8 : 7.5} />
      {small ? null : <circle className="qutie-glint" cx={x + dx + 1.7} cy={48 + dy - 3.6} r={1.8} />}
    </g>
  ));
}
