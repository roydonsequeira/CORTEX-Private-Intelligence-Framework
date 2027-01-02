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

/** On an edge, which is at y = 79.5: the tail hangs over it, or lies on it. */
const TAILS_SITTING: Record<Face, string> = {
  ready: "M65 66C73 75 82 80 83 90C84 99 77 103 71 99",
  working: "M65 66C73 75 82 80 83 90C84 99 77 103 71 99",
  stopped: "M65 66C71 74 73 86 72 103",
  asleep: "M65 66C71 75 80 75 97 75"
};

type QutieProps = {
  face: Face;
  /** 24 px and below: thicker lines and larger eyes. */
  small?: boolean;
  /** On the edge of something: its feet hang over it, and it is close enough to show cheeks. */
  sitting?: boolean;
  /** It was just touched, and shuts its eyes for it. Only when it is ready: a touch hides no state. */
  patted?: boolean;
  className?: string;
};

/**
 * Qutie, the agent in Quietpost: the letter Q, with a face. It is hidden from screen
 * readers: the shell and the message box say in words what the face shows (lib/face.ts).
 */
export function Qutie({ face, small = false, sitting = false, patted = false, className }: QutieProps) {
  const line = small ? 11 : 9;
  return (
    <svg className={cx("qutie", className)} viewBox="6 7 88 88" data-face={face} aria-hidden="true">
      {sitting ? <path className="qutie-body" d="M34 77v9M54 77v9" strokeWidth={line} /> : null}
      <path className="qutie-body" d={(sitting ? TAILS_SITTING : TAILS)[face]} strokeWidth={line} />
      <circle className="qutie-head" cx={44} cy={45} r={30} />
      <g className="qutie-gaze">
        {sitting ? (
          <>
            <ellipse className="qutie-cheek" cx={24} cy={57.5} rx={5} ry={3.4} />
            <ellipse className="qutie-cheek" cx={64} cy={57.5} rx={5} ry={3.4} />
          </>
        ) : null}
        <Eyes face={face} small={small} patted={patted} />
      </g>
      {/* The ring is drawn last, so that a cheek ends behind it. */}
      <circle className="qutie-body" cx={44} cy={45} r={30} strokeWidth={line} />
      {sitting && face === "asleep" ? <path className="qutie-z" d="M78 30h9l-9 10h9M90 13h7l-7 8h7" /> : null}
    </svg>
  );
}

function Eyes({ face, small, patted }: { face: Face; small: boolean; patted: boolean }) {
  const gap = small ? 21 : 22;
  const stroke = small ? 6 : 5;
  const eyes = [44 - gap / 2, 44 + gap / 2];
  if (face === "asleep") {
    return eyes.map((x) => <path key={x} className="qutie-lid" d={`M${x - 6} 48q6 7.5 12 0`} strokeWidth={stroke} />);
  }
  if (face === "stopped") {
    return eyes.map((x) => <path key={x} className="qutie-lid" d={`M${x - 5} 49h10`} strokeWidth={stroke} />);
  }
  if (patted && face === "ready") {
    return eyes.map((x) => <path key={x} className="qutie-lid" d={`M${x - 6} 51q6 -8 12 0`} strokeWidth={stroke} />);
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
