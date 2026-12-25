import { z } from 'zod';

/** storyboard.json v1, see docs/contracts.md. Objects are strict so a misspelt field is an error. */

const unit = z.number().min(0).max(1);
const point = z.tuple([unit, unit]);
const seconds = z.number().positive();
const path = z
  .string()
  .min(1)
  .refine((p) => !p.startsWith('/') && !p.split('/').includes('..'), 'must be a path relative to media_root');

const common = {
  cuts: z.array(z.enum(['landscape', 'portrait'])).min(1).optional(),
  transition: z.enum(['cut', 'fade', 'dissolve']).optional(),
};
const labels = { caption: z.string().optional(), age_label: z.string().optional() };
const move = z.enum(['in', 'out', 'left', 'right', 'none']).optional();
const sound = {
  audio: z.boolean().optional(),
  audio_gain_db: z.number().min(-60).max(24).optional(),
  duck_music_db: z.number().min(-60).max(0).optional(),
};
const imageRef = z.union([path, z.strictObject({ src: path, focus: point.optional() })], {
  error: 'must be a relative path or {"src": path, "focus": [x, y]}',
});
const srcs = z.array(imageRef).min(1);
const cellRef = z.union([path, z.strictObject({ src: path, focus: point.optional(), poster: path.optional() })], {
  error: 'must be a relative path or {"src": path, "focus": [x, y], "poster": path}',
});
const side = {
  layout: z.enum(['full', 'side-left', 'side-right']).optional(),
  lines: z.array(z.string()).min(1).optional(),
};

const shotSchemas = {
  title: z.strictObject({ type: z.literal('title'), text: z.string().min(1), sub: z.string().optional(), dur_s: seconds, ...common }),
  still: z.strictObject({ type: z.literal('still'), src: path, dur_s: seconds, focus: point.optional(), move, ...side, ...labels, ...common }),
  live: z.strictObject({ type: z.literal('live'), src: path, poster: path.optional(), dur_s: seconds, focus: point.optional(), ...sound, ...side, ...labels, ...common }),
  clip: z.strictObject({ type: z.literal('clip'), src: path, in_s: z.number().min(0).optional(), dur_s: seconds, focus: point.optional(), ...sound, ...side, ...labels, ...common }),
  text: z.strictObject({ type: z.literal('text'), lines: z.array(z.string()).min(1), dur_s: seconds, bg: z.enum(['black', 'white']).optional(), ...common }),
  burst: z.strictObject({ type: z.literal('burst'), srcs, each_s: seconds, ...labels, ...common }),
  grid: z.strictObject({
    type: z.literal('grid'), srcs: z.array(cellRef).min(1), cols: z.number().int().min(1).max(12), dur_s: seconds,
    stagger_s: z.number().min(0).optional(), portrait_as: z.enum(['grid', 'sequence']).optional(), ...labels, ...common,
  }),
  face_lapse: z.strictObject({
    type: z.literal('face_lapse'),
    each_s: seconds,
    frames: z
      .array(
        z.strictObject({
          src: path,
          eyes: z
            .tuple([point, point])
            .refine(([a, b]) => Math.hypot(a[0] - b[0], a[1] - b[1]) > 0.005, 'the two eye points are the same'),
          label: z.string().optional(),
        }),
      )
      .min(1),
    ...common,
  }),
  wall: z.strictObject({ type: z.literal('wall'), srcs, dur_s: seconds, end_text: z.string().optional(), ...common }),
};

const shot = z.discriminatedUnion('type', [
  shotSchemas.title, shotSchemas.still, shotSchemas.live, shotSchemas.clip, shotSchemas.text,
  shotSchemas.burst, shotSchemas.grid, shotSchemas.face_lapse, shotSchemas.wall,
]);

const size = z.strictObject({ width: z.number().int().positive().multipleOf(2), height: z.number().int().positive().multipleOf(2) });

const storyboard = z.strictObject({
  version: z.literal(1),
  title: z.string(),
  fps: z.number().int().positive(),
  formats: z.strictObject({ landscape: size, portrait: size }),
  media_root: z.string().min(1),
  music: z.array(
    z.strictObject({
      id: z.string().min(1), src: path, gain_db: z.number().min(-60).max(24).optional(),
      fade_in_s: z.number().min(0).optional(), fade_out_s: z.number().min(0).optional(),
    }),
  ),
  chapters: z
    .array(
      z.strictObject({
        id: z.string().min(1), title: z.string().optional(), subtitle: z.string().optional(),
        music: z.string().nullish(), shots: z.array(shot),
      }),
    )
    .min(1),
});

export type Storyboard = z.infer<typeof storyboard>;
export type Shot = z.infer<typeof shot>;
export type ShotOf<T extends Shot['type']> = Extract<Shot, { type: T }>;
export type ImageRef = z.infer<typeof imageRef>;
export type CellRef = z.infer<typeof cellRef>;
export type Point = [number, number];
export type Cut = 'landscape' | 'portrait';

export const refOf = (r: ImageRef): { src: string; focus?: Point } => (typeof r === 'string' ? { src: r } : r);

export const cellOf = (r: CellRef): { src: string; focus?: Point; poster?: string } => (typeof r === 'string' ? { src: r } : r);
export const isVideo = (src: string) => /\.(mp4|m4v|mov)$/i.test(src);
export const sideOf = (s: Shot): 'left' | 'right' | undefined => {
  if (!('layout' in s) || !s.layout || s.layout === 'full') return undefined;
  return s.layout === 'side-left' ? 'left' : 'right';
};
/** How long a grid cell takes to fade in when cells are staggered. */
export const CELL_FADE_S = 0.5;

/** Rules that need more than one field. */
const shotProblems = (s: Shot): string[] => {
  if ((s.type === 'still' || s.type === 'live' || s.type === 'clip') && s.lines && !sideOf(s)) {
    return ['"lines" needs "layout": "side-left" or "side-right"'];
  }
  if (s.type !== 'grid') return [];
  const problems = s.srcs.map(cellOf).flatMap((c, i) => {
    if (isVideo(c.src) && !c.poster) return [`srcs.${i}: a video cell needs a "poster": ${c.src}`];
    if (!isVideo(c.src) && c.poster) return [`srcs.${i}: "poster" is only for video cells: ${c.src}`];
    return [];
  });
  const visibleAt = s.stagger_s && s.srcs.length > 1 ? (s.srcs.length - 1) * s.stagger_s + CELL_FADE_S : 0;
  if (visibleAt > s.dur_s / 2 + 1e-9) {
    problems.push(`stagger_s: the last cell is fully visible only after ${visibleAt.toFixed(2)} s, but it must be there for at least half of dur_s (${s.dur_s} s)`);
  }
  return problems;
};

/** "chapter "ch1", shot 3 (clip)"; shot numbers are 1-based, as in review notes. */
export const where = (raw: any, c: number, s?: number): string => {
  const ch = raw?.chapters?.[c];
  const head = `chapter ${ch?.id === undefined ? `#${c + 1}` : `"${ch.id}"`}`;
  if (s === undefined) return head;
  return `${head}, shot ${s + 1} (${ch?.shots?.[s]?.type ?? 'no type'})`;
};

export const parseStoryboard = (raw: unknown): { storyboard?: Storyboard; errors: string[] } => {
  const result = storyboard.safeParse(raw);
  if (!result.success) {
    const errors = result.error.issues.map((issue) => {
      const p = [...issue.path];
      let prefix = 'storyboard';
      if (p[0] === 'chapters' && typeof p[1] === 'number') {
        const isShot = p[2] === 'shots' && typeof p[3] === 'number';
        prefix = where(raw, p[1], isShot ? (p[3] as number) : undefined);
        const rest = p.slice(isShot ? 4 : 2);
        if (isShot && rest.length === 1 && rest[0] === 'type') {
          const type = (raw as any).chapters[p[1]].shots[p[3] as number]?.type;
          return `${prefix}: unknown shot type ${JSON.stringify(type)}; expected one of ${Object.keys(shotSchemas).join(', ')}`;
        }
        return `${prefix}: ${rest.length ? `${rest.join('.')}: ` : ''}${issue.message}`;
      }
      return `${prefix}: ${p.length ? `${p.join('.')}: ` : ''}${issue.message}`;
    });
    return { errors };
  }
  const sb = result.data;
  const errors: string[] = [];
  const ids = new Set<string>();
  for (const m of sb.music) {
    if (ids.has(m.id)) errors.push(`storyboard: music id "${m.id}" is used twice`);
    ids.add(m.id);
  }
  sb.chapters.forEach((c, i) => {
    if (c.music && !ids.has(c.music)) errors.push(`${where(sb, i)}: music "${c.music}" is not in the music list`);
    c.shots.forEach((shot, j) => errors.push(...shotProblems(shot).map((e) => `${where(sb, i, j)}: ${e}`)));
  });
  return errors.length ? { errors } : { storyboard: sb, errors };
};
