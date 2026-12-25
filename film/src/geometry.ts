import type { Cut, Point } from './schema.ts';

export type Size = { w: number; h: number };
/** Place an image at natural size with transform: translate(x, y) scale(s), origin top left. */
export type Placement = { x: number; y: number; s: number };
export type Move = 'in' | 'out' | 'left' | 'right' | 'none';

const clamp = (v: number, lo: number, hi: number) => Math.min(hi, Math.max(lo, v));
const lerp = (a: number, b: number, p: number) => a + (b - a) * p;

/** Share of the image that stays visible when it is scaled to fill the frame. */
export const coverShare = (img: Size, frame: Size) => {
  const s = Math.max(frame.w / img.w, frame.h / img.h);
  return (frame.w * frame.h) / (img.w * s * img.h * s);
};

/** Tall photos in the landscape film are shown whole on a blurred backdrop. The portrait cut always fills. */
export const usesBackdrop = (img: Size, frame: Size, cut: Cut) => cut === 'landscape' && coverShare(img, frame) < 0.6;

const KEEP = 0.25; // the focus should land at least this far inside the frame
const MAX_FIT_ZOOM = 1.4;

/** Extra zoom so that a focus near an image edge still lands well inside the frame. */
export const fitZoom = (focus: Point, w0: number, h0: number) => {
  const need = (f: number, size: number) => (size * KEEP) / Math.max(1e-6, Math.min(f, 1 - f));
  return clamp(Math.max(need(focus[0], w0), need(focus[1], h0)), 1, MAX_FIT_ZOOM);
};

/** Ken Burns placement at progress p (0..1) for an image that fills the frame. */
export const coverPlacement = (img: Size, frame: Size, focus: Point, move: Move, durS: number, p: number, cut: Cut): Placement => {
  const s0 = Math.max(frame.w / img.w, frame.h / img.h);
  const w0 = frame.w / (img.w * s0); // visible window at zoom 1, as a share of the image
  const h0 = frame.h / (img.h * s0);
  const fit = cut === 'portrait' ? fitZoom(focus, w0, h0) : 1;
  const amount = clamp(0.025 * durS, 0.04, 0.12);
  const view = (zoom: number, shift: number) => {
    const w = w0 / zoom;
    const h = h0 / zoom;
    return { cx: clamp(focus[0] + shift * w, w / 2, 1 - w / 2), cy: clamp(focus[1], h / 2, 1 - h / 2), w };
  };
  const wide = view(fit, 0);
  const tight = view(fit * (1 + amount), 0);
  const [a, b] = {
    in: [wide, tight], out: [tight, wide], none: [wide, wide],
    left: [view(fit * 1.1, 0.07), view(fit * 1.1, -0.07)],
    right: [view(fit * 1.1, -0.07), view(fit * 1.1, 0.07)],
  }[move] as [typeof wide, typeof wide];
  // Interpolating the window keeps it inside the image for the whole move.
  const w = lerp(a.w, b.w, p);
  const s = frame.w / (w * img.w);
  return { s, x: frame.w / 2 - lerp(a.cx, b.cx, p) * img.w * s, y: frame.h / 2 - lerp(a.cy, b.cy, p) * img.h * s };
};

/** Ken Burns placement for a whole image centred over a backdrop. */
export const containPlacement = (img: Size, frame: Size, focus: Point, move: Move, durS: number, p: number): Placement => {
  const s0 = Math.min(frame.w / img.w, frame.h / img.h);
  const amount = clamp(0.02 * durS, 0.03, 0.08);
  const zoom = { in: 1 + amount * p, out: 1 + amount * (1 - p), none: 1, left: 1, right: 1 }[move];
  const pan = { in: 0, out: 0, none: 0, left: 0.5 - p, right: p - 0.5 }[move] * 0.04 * frame.w;
  const grow = s0 * (zoom - 1);
  return {
    s: s0 * zoom,
    x: (frame.w - img.w * s0) / 2 - focus[0] * img.w * grow + pan * -1,
    y: (frame.h - img.h * s0) / 2 - focus[1] * img.h * grow,
  };
};

/** Where the two eyes sit on screen for every face_lapse frame. */
export const eyeTargets = (frame: Size): [Point, Point] => {
  const d = Math.min(frame.w, frame.h) * 0.21;
  const y = frame.h * 0.43;
  return [[frame.w / 2 - d / 2, y], [frame.w / 2 + d / 2, y]];
};

/** Rotation + scale + shift that puts the two eyes on the targets, as a CSS matrix(). */
export const eyeMatrix = (img: Size, eyes: [Point, Point], frame: Size): [number, number, number, number, number, number] => {
  const [l, r] = eyes[0][0] <= eyes[1][0] ? eyes : [eyes[1], eyes[0]]; // accept either order
  const [tl, tr] = eyeTargets(frame);
  const lx = l[0] * img.w, ly = l[1] * img.h;
  const dx = r[0] * img.w - lx, dy = r[1] * img.h - ly;
  const d2 = dx * dx + dy * dy;
  const a = ((tr[0] - tl[0]) * dx + (tr[1] - tl[1]) * dy) / d2;
  const b = ((tr[1] - tl[1]) * dx - (tr[0] - tl[0]) * dy) / d2;
  return [a, b, -b, a, tl[0] - (a * lx - b * ly), tl[1] - (b * lx + a * ly)];
};

/** Columns and rows for a wall that fills the frame with roughly square cells. */
export const wallLayout = (n: number, frame: Size) => {
  const cols = Math.max(1, Math.round(Math.sqrt((n * frame.w) / frame.h)));
  return { cols, rows: Math.max(1, Math.ceil(n / cols)) };
};
export const WALL_START_ZOOM = 2.4;

/** `cols` is written for the landscape film; the portrait cut swaps to the taller arrangement. */
export const gridLayout = (n: number, cols: number, cut: Cut) => {
  const c = Math.min(cols, n);
  const rows = Math.ceil(n / c);
  return cut === 'portrait' && c > rows ? { cols: rows, rows: Math.ceil(n / rows) } : { cols: c, rows };
};

export type Box = Size & { x: number; y: number };

/** Fills a box around the focus, with an optional slow push towards it. The image always covers the box. */
export const fillPlacement = (img: Size, box: Size, focus: Point, cut: Cut, zoom = 1): Placement => {
  const base = coverPlacement(img, box, focus, 'none', 1, 0, cut);
  const fx = base.x + focus[0] * img.w * base.s;
  const fy = base.y + focus[1] * img.h * base.s;
  return { s: base.s * zoom, x: fx - (fx - base.x) * zoom, y: fy - (fy - base.y) * zoom };
};

/** Two or three tall pictures in one landscape row get their own layout. */
export const isTallRow = (cells: Size[], cols: number, cut: Cut) =>
  cut === 'landscape' && (cells.length === 2 || cells.length === 3) && cols >= cells.length && cells.every((c) => c.h > c.w);

/**
 * Every cell is as high as the frame allows and as wide as its picture needs. Only when the row is
 * too wide are the widest cells narrowed, to one common width. Gaps are equal and the row is centred.
 */
export const tallRow = (cells: Size[], frame: Size): Box[] => {
  const gap = Math.round(Math.min(frame.w, frame.h) * 0.024);
  const h = frame.h - 2 * gap;
  const natural = cells.map((c) => (h * c.w) / c.h);
  let room = frame.w - gap * (cells.length + 1);
  let limit = Infinity;
  const byWidth = [...natural].sort((a, b) => a - b);
  byWidth.forEach((w, i) => {
    const share = room / (byWidth.length - i);
    if (w <= share) room -= w;
    else limit = Math.min(limit, share);
  });
  const widths = natural.map((w) => Math.floor(Math.min(w, limit)));
  let x = Math.round((frame.w - widths.reduce((a, b) => a + b, 0) - gap * (cells.length - 1)) / 2);
  return widths.map((w) => {
    const box = { x, y: gap, w, h };
    x += w + gap;
    return box;
  });
};

/** The picture's box in a side layout: whole, full height, against its side of the frame. */
export const sideBox = (img: Size, frame: Size, side: 'left' | 'right'): Box => {
  const w = Math.round((frame.h * img.w) / img.h);
  return { x: side === 'left' ? 0 : frame.w - w, y: 0, w, h: frame.h };
};

/** Where `lines` may go: clear of the picture and the frame edge, or the lower third of the portrait cut. */
export const linesBox = (img: Size, frame: Size, side: 'left' | 'right', cut: Cut): Box => {
  if (cut === 'portrait') return { x: frame.w * 0.08, y: frame.h * 0.68, w: frame.w * 0.84, h: frame.h * 0.26 };
  const picture = sideBox(img, frame, side);
  const pad = frame.w * 0.055;
  return { x: (side === 'left' ? picture.w : 0) + pad, y: frame.h * 0.1, w: frame.w - picture.w - 2 * pad, h: frame.h * 0.8 };
};
