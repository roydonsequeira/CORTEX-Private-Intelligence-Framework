// The pictures on the stamps. Each one is drawn from what was found, a mark for each
// email, organisation, newsletter, sender or connection, and nothing else. They are
// hidden from screen readers: the count and the words beside them say the same.

import type { ReactNode } from "react";

const W = 246;
const H = 206;
const CX = W / 2;
const CY = H / 2;
/** As far from the middle as a mark can lie on every side. */
const EDGE = Math.min(CX, CY) - 4;
/** The turn between two seeds of a sunflower, which keeps the dots apart. */
const GOLDEN = Math.PI * (3 - Math.sqrt(5));

/** More marks than this can't be told apart, so a picture shows the largest ones. */
export const MOST = { rays: 90, dots: 400, piles: 24, rings: 30, lines: 60, teeth: 14, years: 22 } as const;

const at = (value: number) => Math.round(value * 10) / 10;

function point(radius: number, angle: number, cx = CX, cy = CY): string {
  return `${at(cx + radius * Math.cos(angle))} ${at(cy + radius * Math.sin(angle))}`;
}

function Picture({ children }: { children: ReactNode }) {
  return (
    <svg className="art" viewBox={`0 0 ${W} ${H}`} aria-hidden="true">
      {children}
    </svg>
  );
}

/** One ray for each email that waits: the longer it has waited, the longer the ray. */
export function Rays({ days }: { days: number[] }) {
  const shown = [...days].sort((a, b) => b - a).slice(0, MOST.rays);
  const longest = Math.max(1, ...shown);
  const step = (2 * Math.PI) / Math.max(shown.length, 1);
  const half = Math.min(step * 0.33, 0.16);
  return (
    <Picture>
      {shown.map((wait, index) => {
        const angle = index * step - Math.PI / 2;
        // The longest one ends at the edge: cut off there, all the long ones would look the same.
        const reach = 36 + Math.sqrt(wait / longest) * (EDGE - 36);
        return (
          <path
            key={index}
            className={index % 2 ? "art-paper" : "art-ink"}
            d={`M${point(26, angle)}L${point(reach, angle - half)}L${point(reach, angle + half)}Z`}
          />
        );
      })}
      <circle className="art-ink" cx={CX} cy={CY} r={20} />
    </Picture>
  );
}

/** One dot for each organisation, by how much it writes. One with a known breach is a burst. */
export function Seeds({ items }: { items: Array<{ messages: number; breached: boolean }> }) {
  // Those that are breached always get their place.
  const shown = [...items]
    .sort((a, b) => Number(b.breached) - Number(a.breached) || b.messages - a.messages)
    .slice(0, MOST.dots)
    .sort((a, b) => b.messages - a.messages);
  const most = Math.max(1, ...shown.map((item) => item.messages));
  const room = 97 / Math.sqrt(Math.max(shown.length, 12));
  return (
    <Picture>
      {shown.map((item, index) => {
        const radius = room * Math.sqrt(index + 0.4);
        const x = CX + radius * Math.cos(index * GOLDEN);
        const y = CY + radius * Math.sin(index * GOLDEN);
        if (!item.breached) {
          const size = room * (0.2 + 0.34 * Math.sqrt(item.messages / most));
          return <circle key={index} className="art-ink" cx={at(x)} cy={at(y)} r={at(size)} />;
        }
        const spikes = Array.from({ length: 20 }, (_, k) =>
          point(room * (k % 2 ? 0.36 : 0.86), (k * Math.PI) / 10, x, y)
        );
        return (
          <g key={index}>
            <path className="art-paper" d={`M${spikes.join("L")}Z`} />
            <circle className="art-ink" cx={at(x)} cy={at(y)} r={at(room * 0.18)} />
          </g>
        );
      })}
    </Picture>
  );
}

/** One pile for each newsletter, with a sheet for each of its emails. */
export function Piles({ sizes }: { sizes: number[] }) {
  const shown = [...sizes].sort((a, b) => b - a).slice(0, MOST.piles);
  const column = 214 / Math.max(shown.length, 4);
  const highest = Math.max(1, ...shown);
  // A pile that is too high for the picture gets fewer, thicker sheets.
  const scale = Math.max(1, highest / 36);
  const sheet = Math.min(9.5, (180 * scale) / highest);
  return (
    <Picture>
      {shown.map((size, index) => {
        const sheets = Math.max(1, Math.round(size / scale));
        return Array.from({ length: sheets }, (_, k) => (
          <rect
            key={`${index}-${k}`}
            className={k === sheets - 1 ? "art-paper" : "art-ink"}
            x={at(16 + index * column + (((k * 7 + index * 3) % 5) - 2) * 0.7)}
            y={at(202 - (k + 1) * sheet)}
            width={at(column * 0.82)}
            height={at(Math.max(1, sheet * 0.76))}
          />
        ));
      })}
    </Picture>
  );
}

/** One disc for each risky sender: the same rings twice, a little apart, so nearly the same. */
export function Rings({ count }: { count: number }) {
  const shown = Math.min(count, MOST.rings);
  const columns = Math.max(1, Math.ceil(Math.sqrt(shown * (W / H))));
  const rows = Math.max(1, Math.ceil(shown / columns));
  const size = Math.min(W / columns, H / rows);
  const radius = size / 2 - 3;
  const gap = Math.max(3.4, Math.min(5, radius / 7));
  return (
    <Picture>
      {Array.from({ length: shown }, (_, index) => {
        const inRow = Math.min(columns, shown - Math.floor(index / columns) * columns);
        const x = at(CX + ((index % columns) - (inRow - 1) / 2) * (W / columns));
        const y = at((Math.floor(index / columns) + 0.5) * (H / rows));
        const angle = index * 2.1 + 0.4;
        const off = Math.min(radius * 0.18, gap * (1 + (index % 3) * 0.35));
        const rings = (from: number, cx: number, cy: number, name: string) =>
          Array.from({ length: Math.max(0, Math.floor((radius - from - 1.6) / gap)) }, (_, k) => (
            <circle key={`${name}${k}`} cx={at(cx)} cy={at(cy)} r={at(1.8 + k * gap)} />
          ));
        return (
          <g key={index}>
            <circle className="art-paper" cx={x} cy={y} r={at(radius)} />
            <g className="art-line" strokeWidth={at(gap / 2)}>
              {rings(0, x, y, "a")}
              {rings(off, x + off * Math.cos(angle), y + off * Math.sin(angle), "b")}
            </g>
          </g>
        );
      })}
    </Picture>
  );
}

/**
 * This computer in the middle and the guard around it. Each connection that was made
 * goes through the ring to a dot outside; one that was refused ends inside it.
 */
export function Guarded({ made, refused }: { made: number; refused: number }) {
  const all = made + refused;
  const part = Math.min(1, MOST.lines / Math.max(all, 1));
  const out = made > 0 ? Math.max(1, Math.round(made * part)) : 0;
  const stopped = refused > 0 ? Math.max(1, Math.round(refused * part)) : 0;
  const lines = out + stopped;
  return (
    <Picture>
      {Array.from({ length: lines }, (_, index) => {
        const angle = (index / lines) * 2 * Math.PI - Math.PI / 2;
        // Spread evenly, so the refused ones don't stand together.
        const leaves = Math.floor(((index + 1) * out) / lines) > Math.floor((index * out) / lines);
        return (
          <g key={index} className="art-line" strokeWidth={5} strokeLinecap="round">
            <path d={`M${point(24, angle)}L${point(leaves ? 96 : 60, angle)}`} />
            {leaves ? (
              <path d={`M${point(96, angle)}h0`} strokeWidth={13} />
            ) : (
              <path d={`M${point(60, angle - 0.17)}L${point(60, angle + 0.17)}`} />
            )}
          </g>
        );
      })}
      <circle className="art-line" strokeWidth={9} cx={CX} cy={CY} r={74} />
      <circle className="art-paper" cx={CX} cy={CY} r={27} />
      <circle className="art-ink" cx={CX} cy={CY} r={17} />
    </Picture>
  );
}

/** The agent's key, with one tooth for each tool: what it has no tooth for, it can't open. */
export function Key({ teeth }: { teeth: number }) {
  const shown = Math.min(teeth, MOST.teeth);
  const from = 104;
  const room = 130 / Math.max(shown, 4);
  return (
    <Picture>
      <path className="art-ink" fillRule="evenodd" d="M56 47a46 46 0 1 0 0 92a46 46 0 1 0 0 -92zm0 25a21 21 0 1 1 0 42a21 21 0 1 1 0 -42z" />
      <rect className="art-ink" x={96} y={82} width={138} height={22} />
      {Array.from({ length: shown }, (_, index) => (
        <rect
          key={index}
          className={index % 2 ? "art-ink" : "art-paper"}
          x={at(from + index * room)}
          y={104}
          width={at(room * 0.72)}
          height={34 + ((index * 5) % 4) * 11}
        />
      ))}
    </Picture>
  );
}

/** One ring for each conversation that is kept, as a tree has one for each year. */
export function Years({ count }: { count: number }) {
  const shown = Math.min(count, MOST.years);
  const gap = Math.min(11, 88 / Math.max(shown, 1));
  return (
    <Picture>
      {Array.from({ length: shown }, (_, index) => (
        <circle
          key={index}
          className={index % 3 === 2 ? "art-line art-line-paper" : "art-line"}
          strokeWidth={at(gap * 0.45)}
          cx={at(CX + (shown - index) * 0.9)}
          cy={at(CY - (shown - index) * 0.5)}
          r={at(10 + (index + 1) * gap)}
        />
      ))}
      <circle className="art-ink" cx={at(CX + shown * 0.9)} cy={at(CY - shown * 0.5)} r={10} />
    </Picture>
  );
}
