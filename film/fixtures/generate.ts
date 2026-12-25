/** Writes synthetic media and storyboard.json next to this file. Nothing here comes from a real photo. */
import { mkdir, rm, writeFile } from 'node:fs/promises';
import path from 'node:path';
import type { Point } from '../src/schema.ts';
import { ffmpeg, pool } from '../scripts/proc.ts';

export const FOCUS_RGB = [255, 0, 255] as const;
export const EYE_RGB = [[0, 255, 255], [255, 255, 0]] as const;
export const MUSIC_HZ = 220;
export const CLIP_HZ = 880;

const here = import.meta.dirname;
const media = path.join(here, 'media');

const SEGMENTS = ['abcdef', 'bc', 'abged', 'abgcd', 'fgbc', 'afgcd', 'afgedc', 'abc', 'abcdefg', 'abcdfg'];
type Still = { name: string; w: number; h: number; n: number; hue: number; focus?: Point; eyes?: [Point, Point] };

const hueRgb = (h: number, v: number) => [0, 2, 4].map((k) => Math.round(v * (0.62 + 0.38 * Math.cos(((h + k / 6) * 2 * Math.PI)))));

/** Muted gradient, a grid of lines, a seven-segment number, and pure-colour markers. */
const paint = async (s: Still) => {
  const { w, h } = s;
  const px = Buffer.alloc(w * h * 3);
  const top = hueRgb(s.hue, 190), bottom = hueRgb(s.hue + 0.12, 110);
  for (let y = 0; y < h; y++) {
    for (let x = 0; x < w; x++) {
      const line = x % 128 < 2 || y % 128 < 2 ? 22 : 0;
      for (let c = 0; c < 3; c++) px[(y * w + x) * 3 + c] = top[c]! + ((bottom[c]! - top[c]!) * y) / h + line;
    }
  }
  const rect = (x0: number, y0: number, rw: number, rh: number, rgb: readonly number[]) => {
    for (let y = Math.round(y0); y < y0 + rh; y++) for (let x = Math.round(x0); x < x0 + rw; x++) px.set(rgb, (y * w + x) * 3);
  };
  const disc = (p: Point, r: number, rgb: readonly number[]) => {
    const cx = p[0] * w, cy = p[1] * h;
    for (let y = Math.max(0, Math.floor(cy - r)); y <= Math.min(h - 1, cy + r); y++)
      for (let x = Math.max(0, Math.floor(cx - r)); x <= Math.min(w - 1, cx + r); x++)
        if ((x + 0.5 - cx) ** 2 + (y + 0.5 - cy) ** 2 <= r * r) px.set(rgb, (y * w + x) * 3);
  };
  const size = Math.min(w, h) * 0.12, t = size * 0.18;
  [...String(s.n)].forEach((d, i) => {
    const x = w / 2 - size + i * size * 1.5, y = h * 0.72;
    const seg: Record<string, [number, number, number, number]> = {
      a: [x, y, size, t], g: [x, y + size - t / 2, size, t], d: [x, y + 2 * size - t, size, t],
      f: [x, y, t, size], b: [x + size - t, y, t, size], e: [x, y + size, t, size], c: [x + size - t, y + size, t, size],
    };
    for (const k of SEGMENTS[Number(d)]!) rect(...seg[k]!, [235, 230, 220]);
  });
  if (s.eyes) {
    const cx = (s.eyes[0][0] + s.eyes[1][0]) / 2, cy = (s.eyes[0][1] + s.eyes[1][1]) / 2;
    const d = Math.hypot((s.eyes[0][0] - s.eyes[1][0]) * w, (s.eyes[0][1] - s.eyes[1][1]) * h);
    disc([cx, cy + (d * 0.35) / h], d * 1.25, [222, 184, 158]);
    s.eyes.forEach((e, i) => disc(e, d * 0.12, EYE_RGB[i]!));
  }
  if (s.focus) disc(s.focus, 44, FOCUS_RGB);
  await ffmpeg(['-f', 'rawvideo', '-pix_fmt', 'rgb24', '-s', `${w}x${h}`, '-i', 'pipe:0', '-frames:v', '1', '-pix_fmt', 'yuvj444p', '-q:v', '2', path.join(media, 'proxies', s.name)], px);
};

const L = { w: 2048, h: 1536 }, P = { w: 1536, h: 2048 };
export const FAR_FOCUS: Point = [0.91, 0.3];

const stills: Still[] = [
  { name: 'far.jpg', ...L, n: 1, hue: 0.55, focus: FAR_FOCUS },
  { name: 'tall.jpg', ...P, n: 2, hue: 0.1, focus: [0.4, 0.3] },
  { name: 'pan.jpg', w: 2048, h: 1152, n: 3, hue: 0.33, focus: [0.3, 0.45] },
  { name: 'tall2.jpg', ...P, n: 4, hue: 0.8, focus: [0.6, 0.35] },
  { name: 'poster.jpg', ...L, n: 5, hue: 0.62, focus: [0.5, 0.4] },
  ...Array.from({ length: 12 }, (_, i): Still => ({ name: `s${i + 1}.jpg`, ...(i % 3 === 1 ? P : L), n: i + 10, hue: i / 12, focus: [i % 2 ? 0.2 : 0.8, 0.4] })),
  ...Array.from({ length: 10 }, (_, i): Still => {
    // Faces of different sizes, places and tilts, in portrait and landscape pictures.
    const size = i % 2 ? L : P;
    const cx = 0.35 + 0.035 * i, cy = 0.36 + 0.02 * (i % 4), tilt = (i - 4.5) * 0.06, d = 170 + 28 * i;
    const dx = (Math.cos(tilt) * d) / 2 / size.w, dy = (Math.sin(tilt) * d) / 2 / size.h;
    return { name: `face${i + 1}.jpg`, ...size, n: i + 1, hue: 0.05 * i, eyes: [[cx - dx, cy - dy], [cx + dx, cy + dy]] };
  }),
];

const V = { w: 1152, h: 2048 }; // 9:16
const Q = { w: 1536, h: 1536 };
const tallFace = (name: string, size: { w: number; h: number }, n: number, hue: number, x: number, y: number): Still => ({ name, ...size, n, hue, focus: [x, y] });
const layoutStills = [
  tallFace('t1.jpg', P, 31, 0.08, 0.45, 0.35), tallFace('t2.jpg', P, 32, 0.55, 0.6, 0.4), tallFace('t3.jpg', P, 33, 0.3, 0.16, 0.35),
  tallFace('t4.jpg', P, 34, 0.7, 0.84, 0.35), tallFace('v1.jpg', V, 35, 0.9, 0.5, 0.4), tallFace('v2.jpg', V, 36, 0.4, 0.5, 0.4),
  tallFace('sq.jpg', Q, 37, 0.15, 0.5, 0.4),
];

const clip = (name: string, size: string, durS: number, hz?: number) =>
  ffmpeg([
    '-f', 'lavfi', '-i', `testsrc2=s=${size}:r=30:d=${durS}`,
    ...(hz ? ['-f', 'lavfi', '-i', `sine=f=${hz}:r=48000:d=${durS},volume=6dB`] : []),
    '-c:v', 'libx264', '-preset', 'veryfast', '-pix_fmt', 'yuv420p', ...(hz ? ['-c:a', 'aac', '-ac', '2'] : []), path.join(media, 'clips', name),
  ]);
const music = (name: string, hz: number, durS: number) =>
  ffmpeg(['-f', 'lavfi', '-i', `aevalsrc=0.16*sin(2*PI*${hz}*t)+0.08*sin(2*PI*${hz * 1.5}*t):s=48000:d=${durS}`, '-ac', '2', '-c:a', 'aac', '-b:a', '192k', path.join(media, 'music', name)]);

const both = ['landscape', 'portrait'];
const face = (i: number) => stills.find((s) => s.name === `face${i}.jpg`)!;
const storyboard = {
  version: 1, title: '占位短片', fps: 30,
  formats: { landscape: { width: 1920, height: 1080 }, portrait: { width: 1080, height: 1920 } },
  media_root: 'media',
  music: [
    { id: 'm1', src: 'music/a.m4a', gain_db: -6, fade_in_s: 1, fade_out_s: 3 },
    { id: 'm2', src: 'music/b.m4a', gain_db: -6, fade_in_s: 1, fade_out_s: 3 },
  ],
  chapters: [
    {
      id: 'ch1', title: '第一章', subtitle: '0–1 岁', music: 'm1',
      shots: [
        { type: 'title', text: '第一章', sub: '0–1 岁 · 副标题', dur_s: 4, cuts: both },
        { type: 'still', src: 'proxies/far.jpg', dur_s: 4, focus: FAR_FOCUS, move: 'in', caption: '焦点在很靠右的地方', age_label: '3 个月', cuts: both },
        { type: 'still', src: 'proxies/tall.jpg', dur_s: 4, focus: [0.4, 0.3], move: 'out', caption: '竖着拍的照片，在横屏里完整显示', age_label: '6 个月' },
        { type: 'live', src: 'clips/live.mp4', poster: 'proxies/poster.jpg', dur_s: 3.5, focus: [0.5, 0.4], audio: false },
        { type: 'clip', src: 'clips/tone.mp4', in_s: 0.5, dur_s: 6, focus: [0.5, 0.4], audio: true, audio_gain_db: 0, duck_music_db: -12, caption: '“示例字幕文字”', cuts: both },
        { type: 'still', src: 'proxies/pan.jpg', dur_s: 5, focus: [0.3, 0.45], move: 'left', cuts: both },
        { type: 'burst', srcs: [1, 2, 3, 4, 5, 6].map((i) => (i % 2 ? { src: `proxies/s${i}.jpg`, focus: [0.8, 0.4] } : `proxies/s${i}.jpg`)), each_s: 0.35, transition: 'cut', cuts: both },
        { type: 'text', lines: ['这里是第一行示例文字，', '这里是第二行示例文字，', '这里是第三行示例文字。'], dur_s: 6, bg: 'black' },
      ],
    },
    {
      id: 'ch2', title: '第二章', subtitle: '1–2 岁', music: 'm2',
      shots: [
        { type: 'title', text: '第二章', sub: '1–2 岁 · 副标题文字', dur_s: 3, transition: 'fade' },
        { type: 'still', src: 'proxies/tall2.jpg', dur_s: 4, focus: [0.6, 0.35], cuts: both },
        { type: 'grid', srcs: ['proxies/s1.jpg', { src: 'proxies/s2.jpg', focus: [0.2, 0.4] }, ...[3, 4, 5, 6, 7, 8].map((i) => `proxies/s${i}.jpg`)], cols: 4, dur_s: 5 },
        { type: 'clip', src: 'clips/tall.mp4', in_s: 0, dur_s: 4, audio: false },
        { type: 'face_lapse', each_s: 0.9, cuts: both, frames: Array.from({ length: 10 }, (_, i) => ({ src: `proxies/face${i + 1}.jpg`, eyes: face(i + 1).eyes, label: `${i + 1} 个月` })) },
        { type: 'still', src: 'proxies/s9.jpg', dur_s: 3, move: 'right', transition: 'fade' },
        { type: 'wall', srcs: Array.from({ length: 12 }, (_, i) => `proxies/s${i + 1}.jpg`), dur_s: 8, end_text: '片尾示例文字', cuts: both },
      ],
    },
  ],
};

/** The layouts for tall pictures, apart from the first fixture so that one can be compared over time. */
const at = (name: string) => ({ src: `proxies/${name}`, focus: layoutStills.find((s) => s.name === name)!.focus });
const layouts = {
  ...storyboard, title: '竖图版式',
  chapters: [
    {
      id: 'tall', title: '竖图', music: 'm1',
      shots: [
        { type: 'grid', srcs: [at('t1.jpg'), at('t2.jpg')], cols: 2, dur_s: 5, stagger_s: 0.6, portrait_as: 'sequence', caption: '两张竖图并排', cuts: both },
        { type: 'grid', srcs: [at('t1.jpg'), { src: 'clips/short.mp4', poster: 'proxies/v1.jpg', focus: [0.5, 0.4] }, at('v2.jpg')], cols: 3, dur_s: 6, stagger_s: 0.8, cuts: both },
        { type: 'still', ...at('t2.jpg'), dur_s: 6, layout: 'side-left', cuts: both, age_label: '1 岁 2 个月',
          lines: ['这是一段较长的示例文字，用来检查自动换行，以及标点会不会落在行首？', '这是一行短文字。', '这是另一段示例文字，长度中等，用来检查段落间距。'] },
        { type: 'clip', src: 'clips/voice.mp4', in_s: 0.5, dur_s: 5, focus: [0.5, 0.4], layout: 'side-right', audio: true, duck_music_db: -12, lines: ['一行示例文字'], caption: '“字幕”', cuts: both },
        { type: 'grid', srcs: [at('t3.jpg'), at('t2.jpg'), at('t4.jpg')], cols: 3, dur_s: 6, portrait_as: 'sequence', cuts: both },
        { type: 'live', src: 'clips/short.mp4', poster: 'proxies/v1.jpg', focus: [0.5, 0.4], dur_s: 4.5, layout: 'side-left', lines: ['示例文字，', '这里是第二行。'], cuts: both },
        { type: 'grid', srcs: [at('t1.jpg'), 'proxies/far.jpg', { src: 'clips/live.mp4', poster: 'proxies/poster.jpg' }, at('v2.jpg'), at('sq.jpg')], cols: 3, dur_s: 5, stagger_s: 0.3 },
        { type: 'still', ...at('sq.jpg'), dur_s: 5, layout: 'side-right', lines: ['方图也可以放在一边，', '字还是有地方站。'] },
      ],
    },
  ],
};

export const generate = async () => {
  await rm(media, { recursive: true, force: true });
  await Promise.all(['proxies', 'clips', 'music'].map((d) => mkdir(path.join(media, d), { recursive: true })));
  await Promise.all([
    pool([...stills, ...layoutStills], 6, paint),
    clip('live.mp4', '1440x1080', 2.5, 660),
    clip('tone.mp4', '1920x1080', 7, CLIP_HZ),
    clip('short.mp4', '1080x1920', 2.5),
    clip('voice.mp4', '1080x1920', 6, CLIP_HZ),
    clip('tall.mp4', '1080x1920', 4.5),
    music('a.m4a', MUSIC_HZ, 60),
    music('b.m4a', 330, 10), // shorter than its chapter, so it has to loop
  ]);
  await writeFile(path.join(here, 'storyboard.json'), `${JSON.stringify(storyboard, null, 2)}\n`);
  await writeFile(path.join(here, 'layouts.json'), `${JSON.stringify(layouts, null, 2)}\n`);
};

if (import.meta.main) {
  await generate();
  console.log(`Wrote ${stills.length + layoutStills.length} stills, 5 clips, 2 music files, storyboard.json and layouts.json in ${here}`);
}
