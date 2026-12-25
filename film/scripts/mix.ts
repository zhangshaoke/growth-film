import { writeFile } from 'node:fs/promises';
import path from 'node:path';
import { clipGainAt, musicGainAt, type Timeline } from '../src/timeline.ts';
import { ffmpeg } from './proc.ts';

export const TARGET_LUFS = -16;
const LIMIT_DBTP = -1.5;
const RATE = 48000;
const BLOCK = 240; // gains are set every 5 ms and interpolated in between

export type Loudness = { lufs: number; peakDb: number };

/** Integrated loudness and true peak (EBU R128, ffmpeg's ebur128 filter). */
export const measure = async (input: string[]): Promise<Loudness> => {
  const { stderr } = await ffmpeg([...input, '-map', '0:a:0', '-af', 'ebur128=peak=true:framelog=quiet', '-f', 'null', '-']);
  const summary = stderr.slice(stderr.lastIndexOf('Summary:'));
  const value = (re: RegExp) => { const v = re.exec(summary)?.[1]; return v === undefined || v === '-inf' ? -Infinity : Number(v); };
  return { lufs: value(/I:\s+(-?[\d.]+|-inf) LUFS/), peakDb: value(/Peak:\s+(-?[\d.]+|-inf) dBFS/) };
};

const decode = async (file: string, inS: number, durS: number): Promise<Float32Array> => {
  const { stdout } = await ffmpeg(['-ss', String(inS), '-t', String(durS), '-i', file, '-map', '0:a:0', '-ac', '2', '-ar', String(RATE), '-f', 'f32le', '-']);
  return new Float32Array(stdout.buffer.slice(stdout.byteOffset, stdout.byteOffset + stdout.byteLength - (stdout.byteLength % 8)));
};

/** Adds stereo `src` into `out` from film frame `from` for `dur` frames, with a gain that follows film time. */
const add = (out: Float32Array, src: Float32Array, startS: number, durS: number, loop: boolean, gain: (t: number) => number) => {
  const first = Math.round(startS * RATE);
  const available = src.length / 2;
  if (!available) return;
  const n = Math.min(Math.round(durS * RATE), out.length / 2 - first, loop ? Infinity : available);
  let g0 = gain(first / RATE);
  for (let i = 0; i < n; i += BLOCK) {
    const g1 = gain((first + i + BLOCK) / RATE);
    for (let j = 0; j < BLOCK && i + j < n; j++) {
      const g = g0 + ((g1 - g0) * j) / BLOCK;
      const s = ((i + j) % available) * 2;
      const o = (first + i + j) * 2;
      out[o]! += src[s]! * g;
      out[o + 1]! += src[s + 1]! * g;
    }
    g0 = g1;
  }
};

/** Mixes music and clip sound, sets the loudness, and writes AAC. A constant gain keeps ducking as written. */
export const mixAudio = async (tl: Timeline, root: string, workDir: string, out: string): Promise<{ before: Loudness; after: Loudness }> => {
  const seconds = tl.frames / tl.fps;
  const mix = new Float32Array(Math.round(seconds * RATE) * 2);
  for (const m of tl.music) {
    const src = await decode(path.join(root, m.src), 0, m.dur / tl.fps);
    add(mix, src, m.from / tl.fps, m.dur / tl.fps, true, (t) => musicGainAt(m, tl.clips, tl.fps, t));
  }
  for (const c of tl.clips) {
    const src = await decode(path.join(root, c.src), c.inS, c.dur / tl.fps);
    add(mix, src, c.from / tl.fps, c.dur / tl.fps, false, (t) => clipGainAt(c, tl.fps, t));
  }
  const raw = path.join(workDir, 'mix.f32');
  await writeFile(raw, new Uint8Array(mix.buffer));
  const input = ['-f', 'f32le', '-ar', String(RATE), '-ac', '2', '-i', raw];
  const before = await measure(input);
  let gain = before.lufs < -69 ? 0 : TARGET_LUFS - before.lufs; // a silent film stays silent
  let after = before;
  for (let pass = 0; pass < 4; pass++) {
    // The limiter runs at 192 kHz so that it also catches peaks between samples.
    const chain = `volume=${gain.toFixed(3)}dB,aresample=192000,alimiter=limit=${(10 ** (LIMIT_DBTP / 20)).toFixed(4)}:attack=5:release=120:level=false:latency=true,aresample=${RATE}`;
    await ffmpeg([...input, '-af', chain, '-c:a', 'aac', '-b:a', '256k', out]);
    after = await measure(['-i', out]);
    const miss = TARGET_LUFS - after.lufs;
    if (before.lufs < -69 || Math.abs(miss) <= 0.2) break;
    gain += miss;
  }
  return { before, after };
};
