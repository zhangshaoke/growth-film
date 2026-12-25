import type { Size } from './geometry.ts';

/** Spacing of `lines`, in ems. Shared by the check before rendering and by the drawing itself. */
export const LINE_HEIGHT = 1.7;
export const LINE_GAP = 0.3;
export const LETTER_SPACING = 0.04;
const BASE = 58;
const SMALLEST = 36;

const ems = (text: string) => [...text].reduce((n, ch) => n + (ch.charCodeAt(0) < 0x2e80 ? 0.62 : 1) + LETTER_SPACING, 0);

/** Rows a line takes. One em is kept free per row, because Chinese punctuation may not start a row. */
const rowsOf = (line: string, width: number) => (ems(line) <= width ? 1 : Math.ceil(ems(line) / (width - 1)));
const rowsIn = (lines: string[], width: number) => lines.reduce((n, l) => n + rowsOf(l, width), 0);

/** Largest size (px, for a frame whose short side is 1080 * unit) at which all lines fit, or null. */
export const fitLines = (lines: string[], box: Size, unit: number): number | null => {
  for (let size = BASE; size >= SMALLEST; size--) {
    const rows = rowsIn(lines, box.w / (size * unit));
    if ((rows * LINE_HEIGHT + (lines.length - 1) * LINE_GAP) * size * unit <= box.h) return size * unit;
  }
  return null;
};

/** Narrowest block (px) that needs no more rows, so that wrapped text has even rows and centres well. */
export const blockWidth = (lines: string[], box: Size, size: number): number => {
  const full = box.w / size;
  const rows = rowsIn(lines, full);
  let width = full;
  while (width - 0.25 > 4 && rowsIn(lines, width - 0.25) === rows) width -= 0.25;
  return Math.min(box.w, Math.ceil(width * size) + 2);
};
