/** The width of a page's worth of text is enough to tell where a line ends. */
const MOST_CHARS = 2000;

let context: CanvasRenderingContext2D | null = null;

/**
 * How far the text cursor is across the box, in px from its left edge. Near enough for a
 * pair of eyes: a wrapped line is counted by its width, not by where its words break.
 */
export function caretAcross(box: HTMLTextAreaElement): number {
  context ??= document.createElement("canvas").getContext("2d");
  if (!context) {
    return 0;
  }
  const style = getComputedStyle(box);
  context.font = `${style.fontWeight} ${style.fontSize} ${style.fontFamily}`;
  const before = box.value.slice(Math.max(0, box.selectionEnd - MOST_CHARS), box.selectionEnd);
  const line = before.slice(before.lastIndexOf("\n") + 1);
  return context.measureText(line).width % Math.max(1, box.clientWidth);
}

/** Which way to look from `from` to see `to`: -1 is far to the left, 1 far to the right. */
export function towards(from: number, to: number, reach: number): number {
  const turn = (to - from) / reach;
  return Number.isFinite(turn) ? Math.min(1, Math.max(-1, turn)) : 0;
}
