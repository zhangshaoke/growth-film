/** Times a draft of a film-sized synthetic storyboard: about 13 minutes and 300 shots, every file distinct. */
import { constants } from 'node:fs';
import { copyFile, mkdir, readFile, writeFile } from 'node:fs/promises';
import { spawn, spawnSync } from 'node:child_process';
import path from 'node:path';
import { parseArgs } from 'node:util';

const { values } = parseArgs({ options: { dir: { type: 'string' }, shots: { type: 'string', default: '300' } } });
if (!values.dir) throw new Error('Usage: pnpm bench --dir <temp folder> [--shots 300]');
const film = path.resolve(import.meta.dirname, '..');
const fixtures = path.join(film, 'fixtures');
const dir = path.resolve(values.dir);
const media = path.join(dir, 'media');
await mkdir(media, { recursive: true });

let copies = 0;
/** A new name for the same bytes (an APFS clone), so that no cache can profit from the repetition. */
const fresh = async (src: string) => {
  const name = `${++copies}${path.extname(src)}`;
  await copyFile(path.join(fixtures, 'media', src), path.join(media, name), constants.COPYFILE_FICLONE);
  return name;
};
const base = JSON.parse(await readFile(path.join(fixtures, 'layouts.json'), 'utf8'));
const old = JSON.parse(await readFile(path.join(fixtures, 'storyboard.json'), 'utf8'));
const tall = base.chapters[0].shots.slice(0, 6);
const full = old.chapters[0].shots;
// 13 minutes over 300 shots is 2.6 s each: mostly rows and side layouts, some single pictures and clips.
const cycle = [tall[0], tall[2], tall[4], full[1], tall[1], tall[3], tall[0], full[4], tall[4], tall[5]];
const shots = [];
for (let i = 0; i < Number(values.shots); i++) {
  const s = structuredClone(cycle[i % cycle.length]);
  s.dur_s = 2.6;
  if (s.stagger_s) s.stagger_s = 0.3;
  if (s.type === 'clip') s.in_s = 0.5;
  if (s.src) s.src = await fresh(s.src);
  if (s.poster) s.poster = await fresh(s.poster);
  for (const c of s.srcs ?? []) { c.src = await fresh(c.src); if (c.poster) c.poster = await fresh(c.poster); }
  shots.push(s);
}
const music = await fresh('music/a.m4a');
const file = path.join(dir, 'long.json');
await writeFile(file, JSON.stringify({ ...base, media_root: 'media', music: [{ id: 'm1', src: music, gain_db: -6 }], chapters: [{ id: 'long', music: 'm1', shots }] }));
console.log(`${shots.length} shots, ${(shots.length * 2.6) / 60} min, ${copies} files`);

const started = performance.now();
const child = spawn('node', [path.join(film, 'scripts/render.ts'), '--storyboard', file, '--cut', 'landscape', '--draft', '--out', path.join(dir, 'long.mp4')], { stdio: 'inherit' });
let peak = 0;
const sample = setInterval(() => {
  const rows = spawnSync('ps', ['-Ao', 'pid=,ppid=,rss='], { encoding: 'utf8' }).stdout.trim().split('\n').map((l) => l.trim().split(/\s+/).map(Number));
  const mine = new Set([child.pid]);
  let kb = 0;
  for (let grew = true; grew; ) { grew = false; for (const [pid, ppid] of rows) if (mine.has(ppid) && !mine.has(pid)) { mine.add(pid); grew = true; } }
  for (const [pid, , rss] of rows) if (mine.has(pid)) kb += rss!;
  peak = Math.max(peak, kb);
}, 2000);
const code = await new Promise<number>((resolve) => child.on('close', (c) => resolve(c ?? 1)));
clearInterval(sample);
console.log(`exit ${code}, ${((performance.now() - started) / 60000).toFixed(1)} min, peak ${(peak / 1e6).toFixed(1)} GB resident over all render processes (shared pages counted more than once)`);
process.exit(code);
