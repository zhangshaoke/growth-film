import type { Cut, Shot, Storyboard } from './schema.ts';

/**
 * Every shot owns exactly its own dur_s on the timeline; transitions never shorten the film.
 * - dissolve: the shot fades in over its first 0.4 s while the previous shot is held on
 *   underneath for the same 0.4 s (its "tail").
 * - fade: the previous shot fades to black in its last 0.4 s, then this one fades up from black.
 */
export const TRANSITION_S = 0.4;
export const DUCK_ATTACK_S = 0.3; // music is fully down when the clip starts
export const DUCK_RELEASE_S = 0.6; // and back up this long after it ends
export const DEFAULT_DUCK_DB = -12;
const CLIP_EDGE_S = 0.08; // declick at clip audio edges

export type PlacedShot = {
  shot: Shot; chapter: number; index: number; key: string;
  from: number; dur: number; // frames
  tail: number; // extra frames held under the next shot's dissolve
  fadeIn: number; fadeOut: number; // frames; fadeOut goes to black
};
export type MusicSegment = {
  id: string; src: string; from: number; dur: number; // frames
  gainDb: number; fadeInS: number; fadeOutS: number;
};
export type ClipAudio = { src: string; from: number; dur: number; inS: number; gainDb: number; duckDb: number };
export type Timeline = { fps: number; frames: number; shots: PlacedShot[]; music: MusicSegment[]; clips: ClipAudio[] };

export const shotSeconds = (s: Shot): number => {
  if (s.type === 'burst') return s.srcs.length * s.each_s;
  if (s.type === 'face_lapse') return s.frames.length * s.each_s;
  return s.dur_s;
};

export const inCut = (s: Shot, cut: Cut) => (s.cuts ?? ['landscape']).includes(cut);

export const buildTimeline = (sb: Storyboard, cut: Cut): Timeline => {
  const { fps } = sb;
  const shots: PlacedShot[] = [];
  let t = 0;
  sb.chapters.forEach((c, chapter) =>
    c.shots.forEach((shot, index) => {
      if (!inCut(shot, cut)) return;
      const from = Math.round(t * fps); // round the running sum, so errors do not add up
      t += shotSeconds(shot);
      const dur = Math.max(1, Math.round(t * fps) - from);
      shots.push({ shot, chapter, index, key: `${chapter}-${index}`, from, dur, tail: 0, fadeIn: 0, fadeOut: 0 });
    }),
  );
  shots.forEach((s, i) => {
    const kind = s.shot.transition ?? 'dissolve';
    if (kind === 'cut') return;
    const prev = shots[i - 1];
    const n = Math.min(Math.round(TRANSITION_S * fps), Math.floor(s.dur / 2), prev ? Math.floor(prev.dur / 2) : Infinity);
    s.fadeIn = n;
    if (!prev) return;
    if (kind === 'dissolve') prev.tail = n;
    else prev.fadeOut = n;
  });

  // A track plays on without a break when neighbouring chapters share it.
  const music: MusicSegment[] = [];
  for (const s of shots) {
    const id = sb.chapters[s.chapter]!.music;
    const prev = music.at(-1);
    const track = sb.music.find((m) => m.id === id);
    if (track) {
      if (prev && prev.id === id && prev.from + prev.dur === s.from) prev.dur += s.dur;
      else {
        music.push({
          id: track.id, src: track.src, from: s.from, dur: s.dur, gainDb: track.gain_db ?? 0,
          fadeInS: track.fade_in_s ?? 0, fadeOutS: track.fade_out_s ?? 0,
        });
      }
    }
  }

  const clips: ClipAudio[] = [];
  for (const { shot, from, dur } of shots) {
    if ((shot.type === 'clip' || shot.type === 'live') && shot.audio) {
      clips.push({
        src: shot.src, from, dur, inS: shot.type === 'clip' ? (shot.in_s ?? 0) : 0,
        gainDb: shot.audio_gain_db ?? 0, duckDb: shot.duck_music_db ?? DEFAULT_DUCK_DB,
      });
    }
  }
  const last = shots.at(-1);
  return { fps, frames: last ? last.from + last.dur : 0, shots, music, clips };
};

const clamp01 = (x: number) => Math.min(1, Math.max(0, x));
export const dbToGain = (db: number) => 10 ** (db / 20);

/** Music gain (linear) at film time t. Shared by the Studio preview and the final mix. */
export const musicGainAt = (seg: MusicSegment, clips: ClipAudio[], fps: number, t: number): number => {
  const start = seg.from / fps;
  const end = (seg.from + seg.dur) / fps;
  if (t < start || t >= end) return 0;
  const fade =
    (seg.fadeInS ? clamp01((t - start) / seg.fadeInS) : 1) * (seg.fadeOutS ? clamp01((end - t) / seg.fadeOutS) : 1);
  let duck = 0;
  for (const c of clips) {
    const a = c.from / fps;
    const b = (c.from + c.dur) / fps;
    const amount = t < a ? clamp01(1 - (a - t) / DUCK_ATTACK_S) : t > b ? clamp01(1 - (t - b) / DUCK_RELEASE_S) : 1;
    duck = Math.min(duck, amount * c.duckDb);
  }
  return dbToGain(seg.gainDb + duck) * fade;
};

export const clipGainAt = (c: ClipAudio, fps: number, t: number): number => {
  const a = c.from / fps;
  const b = (c.from + c.dur) / fps;
  return dbToGain(c.gainDb) * clamp01((t - a) / CLIP_EDGE_S) * clamp01((b - t) / CLIP_EDGE_S);
};
