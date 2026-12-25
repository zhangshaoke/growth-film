import { createHash, randomBytes } from 'node:crypto';
import { createReadStream } from 'node:fs';
import { mkdir, mkdtemp, readFile, rm, stat } from 'node:fs/promises';
import http from 'node:http';
import type { AddressInfo } from 'node:net';
import os from 'node:os';
import path from 'node:path';
import { isTallRow, linesBox, usesBackdrop } from '../src/geometry.ts';
import type { FilmProps, MediaInfo } from '../src/media.ts';
import { cellOf, isVideo, parseStoryboard, refOf, sideOf, where, type Shot, type Storyboard } from '../src/schema.ts';
import { fitLines } from '../src/textfit.ts';
import { inCut } from '../src/timeline.ts';
import { jpegInfo } from './jpeg.ts';
import { ffmpeg, pool, run } from './proc.ts';

/** A problem in the storyboard or its media: printed as is, without a stack trace. */
export class StoryboardError extends Error {}

const PROBES = 8;
type Kind = 'image' | 'video' | 'audio';
type Use = { src: string; kind: Kind; at: string };

const usesOf = (sb: Storyboard): Use[] => {
  const uses: Use[] = sb.music.map((m) => ({ src: m.src, kind: 'audio', at: `music "${m.id}"` }));
  sb.chapters.forEach((c, ci) =>
    c.shots.forEach((s, si) => {
      const add = (src: string, kind: Kind) => uses.push({ src, kind, at: where(sb, ci, si) });
      if (s.type === 'still') add(s.src, 'image');
      if (s.type === 'clip' || s.type === 'live') add(s.src, 'video');
      if (s.type === 'live' && s.poster) add(s.poster, 'image');
      if (s.type === 'burst' || s.type === 'wall') s.srcs.forEach((r) => add(refOf(r).src, 'image'));
      if (s.type === 'grid') {
        s.srcs.map(cellOf).forEach((r) => {
          add(r.src, isVideo(r.src) ? 'video' : 'image');
          if (r.poster) add(r.poster, 'image');
        });
      }
      if (s.type === 'face_lapse') s.frames.forEach((f) => add(f.src, 'image'));
    }),
  );
  return uses;
};

type Probe = { w: number; h: number; durS?: number; hasAudio?: boolean; orientation?: number };
const probe = async (file: string, kind: Kind): Promise<Probe | string> => {
  const info = await stat(file).catch(() => null);
  if (!info?.isFile()) return 'file not found';
  if (kind === 'image') return (await jpegInfo(file)) ?? 'not a readable JPEG';
  try {
    const { stdout } = await run('ffprobe', ['-v', 'error', '-show_entries', 'stream=codec_type,width,height,duration:format=duration:stream_side_data=rotation', '-of', 'json', file]);
    const data = JSON.parse(stdout.toString());
    const video = data.streams.find((s: any) => s.codec_type === 'video');
    const hasAudio = data.streams.some((s: any) => s.codec_type === 'audio');
    if (kind === 'video' && !video) return 'has no video track';
    if (kind === 'audio' && !hasAudio) return 'has no audio track';
    const turned = Math.abs(video?.side_data_list?.find((d: any) => d.rotation)?.rotation ?? 0) % 180 === 90;
    const [w, h] = turned ? [video.height, video.width] : [video?.width ?? 0, video?.height ?? 0];
    return { w, h, hasAudio, durS: Number((kind === 'video' && video.duration) || data.format.duration) };
  } catch (e) {
    if (String(e).includes('not installed')) throw e;
    return 'not a readable media file';
  }
};

export type Prepared = { props: FilmProps; root: string; workDir: string; close: () => Promise<void> };

/** Validates the storyboard and its media, makes the small helper images, and serves everything on localhost. */
export const prepare = async (storyboardPath: string): Promise<Prepared> => {
  const file = path.resolve(storyboardPath);
  let raw: unknown;
  try {
    raw = JSON.parse(await readFile(file, 'utf8'));
  } catch (e) {
    throw new StoryboardError(`Cannot read storyboard ${file}: ${(e as Error).message}`);
  }
  const parsed = parseStoryboard(raw);
  const fail = (errors: string[]) => {
    throw new StoryboardError(`Storyboard has ${errors.length} problem(s):\n${errors.map((e) => `  - ${e}`).join('\n')}`);
  };
  if (!parsed.storyboard) return fail(parsed.errors) as never;
  const sb = parsed.storyboard;
  const root = path.resolve(path.dirname(file), sb.media_root);

  const uses = usesOf(sb);
  const unique = [...new Map(uses.map((u) => [`${u.kind}:${u.src}`, u])).values()];
  const probes = new Map<string, Probe | string>();
  await pool(unique, PROBES, async (u) => { probes.set(`${u.kind}:${u.src}`, await probe(path.join(root, u.src), u.kind)); });
  const errors = uses.flatMap((u) => {
    const r = probes.get(`${u.kind}:${u.src}`)!;
    return typeof r === 'string' ? [`${u.at}: ${r}: ${u.src}`] : [];
  });
  sb.chapters.forEach((c, ci) =>
    c.shots.forEach((s, si) => {
      if (s.type !== 'clip' && s.type !== 'live') return;
      const r = probes.get(`video:${s.src}`)!;
      if (typeof r === 'string') return;
      if (s.audio && !r.hasAudio) errors.push(`${where(sb, ci, si)}: "audio" is true but the file has no audio track: ${s.src}`);
      if (s.type === 'clip' && (s.in_s ?? 0) + s.dur_s > r.durS! + 0.1) {
        errors.push(`${where(sb, ci, si)}: in_s + dur_s is ${((s.in_s ?? 0) + s.dur_s).toFixed(2)} s but the file is ${r.durS!.toFixed(2)} s long: ${s.src}`);
      }
    }),
  );
  sb.chapters.forEach((c, ci) =>
    c.shots.forEach((s, si) => {
      const side = sideOf(s);
      if (!side || !('src' in s)) return;
      const r = probes.get(`${s.type === 'still' ? 'image' : 'video'}:${s.src}`)!;
      if (typeof r === 'string') return;
      if (r.w > r.h) return void errors.push(`${where(sb, ci, si)}: a side layout needs a tall picture, this one is ${r.w}x${r.h}: ${s.src}`);
      for (const cut of ['landscape', 'portrait'] as const) {
        const { width: w, height: h } = sb.formats[cut];
        if (!s.lines || !inCut(s, cut)) continue;
        if (fitLines(s.lines, linesBox(r, { w, h }, side, cut), Math.min(w, h) / 1080) === null) {
          errors.push(`${where(sb, ci, si)}: "lines" do not fit beside the picture in the ${cut} cut at a readable size; shorten them`);
        }
      }
    }),
  );
  if (errors.length) fail([...new Set(errors)]);

  const workDir = await mkdtemp(path.join(os.tmpdir(), 'gf-film-'));
  const files = new Map<string, string>(); // URL name -> file on disk; nothing else is served
  const token = randomBytes(12).toString('hex');
  const server = http.createServer((req, res) => void serve(files, token, req, res));
  await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', resolve));
  const origin = `http://127.0.0.1:${(server.address() as AddressInfo).port}/${token}/`;
  const close = async () => {
    server.closeAllConnections();
    await new Promise((resolve) => server.close(resolve));
    await rm(workDir, { recursive: true, force: true });
  };

  try {
    await mkdir(path.join(workDir, 'small'));
    const publish = (disk: string) => {
      const name = createHash('sha1').update(disk).digest('hex') + path.extname(disk).toLowerCase();
      files.set(name, disk);
      return origin + name;
    };
    const media: FilmProps['media'] = {};
    for (const u of unique) {
      const r = probes.get(`${u.kind}:${u.src}`) as Probe;
      const info: MediaInfo = { url: publish(path.join(root, u.src)), w: r.w, h: r.h };
      if (r.durS !== undefined) Object.assign(info, { durS: r.durS, hasAudio: r.hasAudio });
      media[u.src] = info;
    }

    // Helper images: a tiny blurred backdrop, and reduced copies so a 250-picture wall fits in memory.
    const jobs = new Map<string, () => Promise<void>>();
    const small = (src: string, tag: string) => path.join(workDir, 'small', `${createHash('sha1').update(src).digest('hex')}-${tag}.jpg`);
    const backdrop = (src: string, seekS?: number) =>
      jobs.set(`b:${src}`, async () => {
        const out = small(src, 'backdrop');
        await ffmpeg([...(seekS ? ['-ss', String(seekS)] : []), '-i', path.join(root, src), '-frames:v', '1', '-vf', 'scale=160:160:force_original_aspect_ratio=decrease,gblur=sigma=7', '-q:v', '2', out]);
        media[src]!.backdropUrl = publish(out);
      });
    const calm = (src: string, seekS?: number) =>
      jobs.set(`c:${src}`, async () => {
        const out = small(src, 'calm');
        await ffmpeg([...(seekS ? ['-ss', String(seekS)] : []), '-i', path.join(root, src), '-frames:v', '1', '-vf', 'scale=96:96,gblur=sigma=30', '-q:v', '2', out]);
        media[src]!.calmUrl = publish(out);
      });
    const thumb = (src: string, edge: number) =>
      jobs.set(`t:${src}`, async () => {
        if (((probes.get(`image:${src}`) as Probe).orientation ?? 1) !== 1) return; // keep Chrome's own rotation
        const out = small(src, 'thumb');
        await ffmpeg(['-i', path.join(root, src), '-frames:v', '1', '-vf', `scale=${edge}:${edge}:force_original_aspect_ratio=decrease:force_divisible_by=2`, '-q:v', '3', out]);
        media[src]!.thumbUrl = publish(out);
      });
    const landscape = { w: sb.formats.landscape.width, h: sb.formats.landscape.height };
    const needs = (src: string) => usesBackdrop(media[src]!, landscape, 'landscape');
    const edges = new Map<string, number>();
    const eachShot = (s: Shot) => {
      if (s.type === 'still' && needs(s.src)) backdrop(s.src);
      if ((s.type === 'clip' || s.type === 'live') && needs(s.src)) backdrop(s.src, s.type === 'clip' ? s.in_s : 0);
      if (s.type === 'live' && s.poster && needs(s.poster)) backdrop(s.poster);
      if (s.type === 'burst') s.srcs.forEach((r) => needs(refOf(r).src) && backdrop(refOf(r).src));
      if (s.type === 'face_lapse') s.frames.forEach((f) => backdrop(f.src));
      if (sideOf(s) && 'src' in s) calm(s.src, s.type === 'clip' ? s.in_s : 0);
      if (s.type === 'grid') {
        const cells = s.srcs.map(cellOf);
        if (isTallRow(cells.map((r) => media[r.src]!), s.cols, 'landscape')) calm(cells[0]!.src);
      }
      if (s.type === 'grid' || s.type === 'wall') {
        const edge = s.srcs.length > 60 ? 640 : s.srcs.length > 6 ? 1280 : 2048;
        const pictures = s.type === 'grid' ? s.srcs.map(cellOf).map((r) => r.poster ?? r.src) : s.srcs.map((r) => refOf(r).src);
        pictures.forEach((src) => edges.set(src, Math.max(edge, edges.get(src) ?? 0)));
      }
    };
    sb.chapters.forEach((c) => c.shots.forEach(eachShot));
    edges.forEach((edge, src) => edge < Math.max(media[src]!.w, media[src]!.h) && thumb(src, edge));
    await pool([...jobs.values()], PROBES, (job) => job());
    return { props: { storyboard: sb, media }, root, workDir, close };
  } catch (e) {
    await close();
    throw e;
  }
};

const TYPES: Record<string, string> = {
  '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.mp4': 'video/mp4', '.m4a': 'audio/mp4', '.mp3': 'audio/mpeg', '.wav': 'audio/wav',
};
const serve = async (files: Map<string, string>, token: string, req: http.IncomingMessage, res: http.ServerResponse) => {
  const [, given, name] = (req.url ?? '').split('?')[0]!.split('/');
  const disk = given === token && name ? files.get(name) : undefined;
  const size = disk ? (await stat(disk).catch(() => null))?.size : undefined;
  if (!disk || size === undefined) return void res.writeHead(404).end();
  const headers: http.OutgoingHttpHeaders = {
    'content-type': TYPES[path.extname(disk).toLowerCase()] ?? 'application/octet-stream',
    'accept-ranges': 'bytes', 'access-control-allow-origin': '*', 'cross-origin-resource-policy': 'cross-origin',
  };
  const m = /^bytes=(\d*)-(\d*)$/.exec(req.headers.range ?? '');
  let start = 0, end = size - 1;
  if (m && (m[1] || m[2])) {
    start = m[1] ? Number(m[1]) : Math.max(0, size - Number(m[2]));
    end = m[1] && m[2] ? Math.min(Number(m[2]), size - 1) : size - 1;
    if (start > end) return void res.writeHead(416, { 'content-range': `bytes */${size}` }).end();
    headers['content-range'] = `bytes ${start}-${end}/${size}`;
  }
  headers['content-length'] = end - start + 1;
  res.writeHead(m ? 206 : 200, headers);
  if (req.method === 'HEAD') return void res.end();
  createReadStream(disk, { start, end }).on('error', () => res.destroy()).pipe(res);
};
