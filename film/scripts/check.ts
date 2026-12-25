/** Renders the fixture in both cuts (one at a time, for honest timings) and measures the results. */
import { readFile } from 'node:fs/promises';
import path from 'node:path';
import { parseArgs } from 'node:util';
import { CLIP_HZ, EYE_RGB, FOCUS_RGB, MUSIC_HZ } from '../fixtures/generate.ts';
import { eyeTargets, linesBox, sideBox, tallRow, type Box } from '../src/geometry.ts';
import { cellOf, parseStoryboard, type Cut } from '../src/schema.ts';
import { buildTimeline, shotSeconds, type Timeline } from '../src/timeline.ts';
import { TARGET_LUFS, measure } from './mix.ts';
import { ffmpeg, pool, run } from './proc.ts';

const { values } = parseArgs({ options: { dir: { type: 'string' }, 'skip-render': { type: 'boolean', default: false }, board: { type: 'string', multiple: true, default: ['storyboard', 'layouts'] } } });
if (!values.dir) throw new Error('Usage: pnpm check --dir <folder for the renders> [--skip-render] [--board storyboard|layouts]');
const film = path.resolve(import.meta.dirname, '..');
let failed = 0;
const report = (ok: boolean, name: string, detail: string) => { if (!ok) failed++; console.log(`${ok ? 'PASS' : 'FAIL'}  ${name}: ${detail}`); };

const frameAt = async (file: string, frame: number) =>
  (await ffmpeg(['-ss', ((frame + 0.25) / 30).toFixed(4), '-i', file, '-frames:v', '1', '-vf', 'scale=in_color_matrix=bt709', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-'])).stdout;
/** Centre of all pixels close to a marker colour. */
const find = (px: Buffer, width: number, rgb: readonly number[]) => {
  let n = 0, sx = 0, sy = 0;
  for (let i = 0; i < px.length; i += 3) {
    if (Math.abs(px[i]! - rgb[0]!) + Math.abs(px[i + 1]! - rgb[1]!) + Math.abs(px[i + 2]! - rgb[2]!) > 90) continue;
    n++; sx += (i / 3) % width; sy += Math.floor(i / 3 / width);
  }
  return n ? { n, x: sx / n + 0.5, y: sy / n + 0.5 } : null;
};
const crop = (px: Buffer, width: number, b: Box) => {
  const w = Math.floor(b.w), rows: Buffer[] = [];
  for (let y = Math.ceil(b.y); y < b.y + b.h - 1; y++) rows.push(px.subarray((y * width + Math.ceil(b.x)) * 3, (y * width + Math.ceil(b.x) + w) * 3));
  return { px: Buffer.concat(rows), w };
};
/** Bounding box of near-white pixels, the colour of the text. */
const textBounds = (px: Buffer, width: number, area: Box) => {
  let x0 = Infinity, y0 = Infinity, x1 = -1, y1 = -1;
  for (let y = area.y; y < area.y + area.h; y++) for (let x = area.x; x < area.x + area.w; x++) {
    const o = (y * width + x) * 3;
    if (px[o]! > 200 && px[o + 1]! > 200 && px[o + 2]! > 190) { x0 = Math.min(x0, x); x1 = Math.max(x1, x); y0 = Math.min(y0, y); y1 = Math.max(y1, y); }
  }
  return { x0, y0, x1, y1 };
};
/** Level of one frequency in dB, over [from, to) seconds. */
const tone = (pcm: Float32Array, hz: number, from: number, to: number) => {
  let re = 0, im = 0;
  const a = Math.round(from * 48000), b = Math.round(to * 48000);
  for (let i = a; i < b; i++) { const p = (2 * Math.PI * hz * i) / 48000; re += pcm[i]! * Math.cos(p); im += pcm[i]! * Math.sin(p); }
  return 20 * Math.log10((2 * Math.hypot(re, im)) / (b - a));
};

async function checkLayouts(file: string, tl: Timeline, cut: Cut, width: number, height: number) {
  const frame = { w: width, h: height };
  const grids = tl.shots.filter((p) => p.shot.type === 'grid');
  if (cut === 'landscape') {
    const P = { w: 1536, h: 2048 };
    for (const [g, n] of [[0, 2], [2, 3]] as const) {
      const s = grids[g]!;
      const px = await frameAt(file, s.from + s.dur - 2);
      const seen = tallRow(Array(n).fill(P), frame).map((b) => { const c = crop(px, width, b); const m = find(c.px, c.w, FOCUS_RGB); return m ? m.x / b.w : NaN; });
      report(seen.every((x) => x > 0.15 && x < 0.85), `${n} tall cells keep the focus inside`, `at ${seen.map((x) => x.toFixed(2)).join(', ')} of each cell's width`);
    }
    for (const s of tl.shots) {
      if (!('lines' in s.shot) || !('layout' in s.shot) || !s.shot.lines) continue;
      const side = s.shot.layout === 'side-left' ? 'left' : 'right';
      const img = s.shot.src.includes('sq') ? { w: 1, h: 1 } : s.shot.type === 'still' ? P : { w: 9, h: 16 };
      const pic = sideBox(img, frame, side), box = linesBox(img, frame, side, cut);
      const free = { x: side === 'left' ? pic.w + 2 : 0, y: 0, w: width - pic.w - 2, h: height };
      const t = textBounds(await frameAt(file, s.from + s.dur - 2), width, free);
      report(t.x1 > 0 && t.x0 >= box.x - 2 && t.x1 <= box.x + box.w + 2 && t.y0 >= box.y && t.y1 <= box.y + box.h, `text of shot ${s.index + 1} stays in its space`,
        `${Math.round(t.x0 - free.x)} px and ${Math.round(free.x + free.w - t.x1)} px free at the sides, ${t.y0} px and ${height - t.y1} px above and below`);
    }
    // The clip in the middle cell must melt into its poster without a jump.
    const s = grids[1]!, at = s.from + 24 + 45;
    const { stdout } = await ffmpeg(['-ss', ((at + 0.25) / 30).toFixed(4), '-i', file, '-frames:v', '36', '-vf', `crop=500:900:${width / 2 - 250}:90,scale=50:90`, '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-']);
    const size = 50 * 90 * 3;
    const diff = (a: number, b: number) => { let d = 0; for (let i = 0; i < size; i++) d += Math.abs(stdout[a * size + i]! - stdout[b * size + i]!); return d / size; };
    const steps = Array.from({ length: 35 }, (_, i) => diff(i, i + 1));
    const total = diff(0, 35);
    report(total > 20 && Math.max(...steps) < total * 0.2 && diff(33, 35) < 1, 'a short clip settles on its poster smoothly', `largest step ${((100 * Math.max(...steps)) / total).toFixed(0)}% of the whole change, still afterwards`);
  } else {
    const s = grids[2]!;
    const seen = await pool([0, 1, 2], 3, async (i) => find(await frameAt(file, Math.round(s.from + (s.dur * (i + 0.7)) / 3)), width, FOCUS_RGB));
    report(seen.every((m) => m && m.x / width > 0.2 && m.x / width < 0.8 && m.y / height > 0.2 && m.y / height < 0.8), 'sequence shows each cell full frame around its focus', seen.map((m) => (m ? `(${(m.x / width).toFixed(2)}, ${(m.y / height).toFixed(2)})` : 'not found')).join(' '));
  }
}

for (const name of values.board) for (const cut of ['landscape', 'portrait'] as Cut[]) {
  const board = path.join(film, `fixtures/${name}.json`);
  const sb = parseStoryboard(JSON.parse(await readFile(board, 'utf8'))).storyboard!;
  const file = path.join(values.dir, `${name}-${cut}.mp4`);
  console.log(`-- ${name}, ${cut}`);
  if (!values['skip-render']) {
    const t = performance.now();
    await run('node', [path.join(film, 'scripts/render.ts'), '--storyboard', board, '--cut', cut, '--out', file]);
    console.log(`TIME  ${cut}: ${((performance.now() - t) / 1000).toFixed(1)} s to render`);
  }
  const tl = buildTimeline(sb, cut);
  const { width, height } = sb.formats[cut];
  const probe = JSON.parse((await run('ffprobe', ['-v', 'error', '-show_entries', 'stream=codec_name,width,height,r_frame_rate:format=duration', '-of', 'json', file])).stdout.toString());
  const [v, a] = probe.streams;
  report(v.codec_name === 'h264' && a?.codec_name === 'aac' && v.width === width && v.height === height && v.r_frame_rate === '30/1', `${cut} format`, `${v.codec_name} ${v.width}x${v.height} ${v.r_frame_rate}, ${a?.codec_name}`);
  const sum = tl.shots.reduce((n, s) => n + shotSeconds(s.shot), 0);
  const got = Number(probe.format.duration);
  report(Math.abs(got - sum) < 0.5, `${cut} duration`, `${got.toFixed(3)} s, shots add up to ${sum.toFixed(3)} s`);
  const loud = await measure(['-i', file]);
  report(Math.abs(loud.lufs - TARGET_LUFS) <= 1 && loud.peakDb < 0, `${cut} loudness`, `${loud.lufs} LUFS, true peak ${loud.peakDb} dBFS`);

  if (name === 'layouts') await checkLayouts(file, tl, cut, width, height);
  if (name === 'storyboard' && cut === 'portrait') {
    const s = tl.shots.find((p) => p.shot.type === 'still' && p.shot.focus?.[0] === 0.91)!;
    const frames = [s.fadeIn + 1, Math.round(s.dur / 2), s.dur - 1];
    const seen = await pool(frames, 3, async (f) => find(await frameAt(file, s.from + f), width, FOCUS_RGB));
    const ok = seen.every((m) => m && m.x / width >= 0.2 && m.x / width <= 0.8 && m.y / height >= 0.2 && m.y / height <= 0.8);
    report(ok, 'focus (0.91, 0.30) in portrait', seen.map((m) => (m ? `(${(m.x / width).toFixed(3)}, ${(m.y / height).toFixed(3)})` : 'not found')).join(' '));
  }

  if (name === 'storyboard') {
    const lapse = tl.shots.find((p) => p.shot.type === 'face_lapse')!;
    const each = lapse.dur / 10;
    const targets = eyeTargets({ w: width, h: height });
    const eyes = await pool([...Array(10).keys()], 4, async (i) => {
      const px = await frameAt(file, Math.floor(lapse.from + each * (i + 0.5))); // after its cross-fade, before any fade-out
      return EYE_RGB.map((rgb) => find(px, width, rgb));
    });
    const off = eyes.flatMap((pair) => pair.map((m, k) => (m ? Math.hypot(m.x - targets[k]![0], m.y - targets[k]![1]) : Infinity)));
    report(Math.max(...off) <= 3, `${cut} face_lapse eyes`, `10 frames, at most ${Math.max(...off).toFixed(2)} px from the fixed positions`);
  }

  const { stdout } = await ffmpeg(['-i', file, '-map', '0:a:0', '-ac', '1', '-ar', '48000', '-f', 'f32le', '-']);
  const pcm = new Float32Array(new Uint8Array(stdout).buffer);
  const c = tl.clips[0]!;
  const start = c.from / 30, end = (c.from + c.dur) / 30;
  const spans: [number, number][] = [[start - 2.5, start - 0.5], [start + 1, end - 1], [end + 1, end + 3]];
  const m = spans.map(([x, y]) => tone(pcm, MUSIC_HZ, x, y));
  const voice = spans.map(([x, y]) => tone(pcm, CLIP_HZ, x, y));
  const want = -c.duckDb;
  report(Math.abs(m[0]! - m[1]! - want) < 0.5 && Math.abs(m[2]! - m[1]! - want) < 0.5 && voice[1]! - Math.max(voice[0]!, voice[2]!) > 30, `${cut} ducking`,
    `music ${m.map((x) => x.toFixed(1)).join(' / ')} dB before/during/after (want a ${want} dB drop); clip tone ${voice.map((x) => x.toFixed(1)).join(' / ')} dB`);
}
console.log(failed ? `${failed} check(s) failed` : 'All checks passed');
process.exitCode = failed ? 1 : 0;
