import type { CSSProperties } from 'react';
import type { Coding } from '../api';

// How coded passages are drawn. Every code has a line of its own under the words it is
// applied to, so that all codes on a passage can be seen. The lines are 2 px high and 1 px
// apart. There is room for four before the next row of text: three codes have their own,
// further ones share a grey one.
const LINES = 3;
const LINE_HEIGHT = 2;
const LINE_STEP = LINE_HEIGHT + 1;
const FURTHER_CODES = '#94a3b8';
const NO_COLOR = '#6366f1';

const length = (c: Coding) => c.end_pos - c.start_pos;

/** On which line under the text each coding is drawn, by its ID; 0 is next to the text.
 *  A coding keeps its line from its first to its last word. Codings of the same code that
 *  overlap (two people coded the same words) share one. */
export function codingLines(codings: Coding[]): Map<number, number> {
  const lineOf = new Map<number, number>();
  const taken: { code: number; until: number }[] = [];  // per line: by which code, up to where
  const inOrder = codings
    .filter((c) => length(c) > 0)
    .sort((a, b) => a.start_pos - b.start_pos || length(b) - length(a) || a.id - b.id);
  for (const c of inOrder) {
    const same = taken.findIndex((line) => line.code === c.code_id && line.until > c.start_pos);
    const free = taken.findIndex((line) => line.until <= c.start_pos);
    const line = same >= 0 ? same : free >= 0 ? free : taken.length;
    taken[line] = {
      code: c.code_id,
      until: same >= 0 ? Math.max(taken[same].until, c.end_pos) : c.end_pos,
    };
    lineOf.set(c.id, line);
  }
  return lineOf;
}

/** How a piece of coded text is drawn, given the codings on it. A line is dashed where only
 *  model runs applied the code. The background has the colour of the shortest coding, hand
 *  codings first; without `inCodeColor` (a choice in Settings) it is grey, a little darker
 *  the more codes meet. */
export function passageStyle(
  here: Coding[], lineOf: Map<number, number>, inCodeColor: boolean,
): CSSProperties {
  const lines: { color: string; dashed: boolean }[] = [];
  for (const c of here) {
    const line = Math.min(lineOf.get(c.id) ?? 0, LINES);
    lines[line] = {
      color: line < LINES ? c.code_color ?? NO_COLOR : FURTHER_CODES,
      dashed: c.run_id != null && (lines[line]?.dashed ?? true),
    };
  }
  const images: string[] = [];
  const sizes: string[] = [];
  const positions: string[] = [];
  lines.forEach(({ color, dashed }, line) => {
    images.push(dashed
      ? `linear-gradient(90deg, ${color} 62%, transparent 62%)`
      : `linear-gradient(${color}, ${color})`);
    sizes.push(`${dashed ? '8px' : '100%'} ${LINE_HEIGHT}px`);
    positions.push(`0 calc(100% - ${(lines.length - 1 - line) * LINE_STEP}px)`);
  });

  let backgroundColor: string;
  if (inCodeColor) {
    const byHand = here.filter((c) => c.run_id == null);
    const shortest = (byHand.length > 0 ? byHand : here)
      .reduce((a, b) => (length(b) < length(a) ? b : a));
    backgroundColor = `${shortest.code_color ?? NO_COLOR}${byHand.length > 0 ? '30' : '14'}`;
  } else {
    const codes = new Set(here.map((c) => c.code_id)).size;
    backgroundColor = `rgba(100, 116, 139, ${Math.min(0.02 + 0.05 * codes, 0.24)})`;
  }
  return {
    backgroundColor,
    backgroundImage: images.join(', '),
    backgroundSize: sizes.join(', '),
    backgroundPosition: positions.join(', '),
    backgroundRepeat: 'repeat-x',
    paddingBottom: lines.length * LINE_STEP,
    // Between the text and the letters of the next row are about 0.83 em (at a line height of
    // 1.8). Where the lines need more, in small text above all, this row gets it.
    lineHeight: lines.length > 2
      ? `calc(1.8em + 2 * max(0px, ${lines.length * LINE_STEP + 1}px - 0.83em))`
      : undefined,
  };
}
