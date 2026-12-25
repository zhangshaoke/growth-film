import { bundle } from '@remotion/bundler';
import { renderMedia, selectComposition } from '@remotion/renderer';
import { mkdir, rename, rm } from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import { parseArgs } from 'node:util';
import type { Cut } from '../src/schema.ts';
import { buildTimeline } from '../src/timeline.ts';
import { TARGET_LUFS, mixAudio } from './mix.ts';
import { StoryboardError, prepare } from './prepare.ts';
import { ffmpeg } from './proc.ts';

const USAGE = 'Usage: pnpm render --storyboard <path> --cut landscape|portrait --out <file.mp4> [--draft] [--concurrency <n>]';
const film = path.resolve(import.meta.dirname, '..');

const main = async () => {
  const { values } = parseArgs({
    args: process.argv.slice(2).filter((a) => a !== '--'),
    options: {
      storyboard: { type: 'string' }, cut: { type: 'string' }, out: { type: 'string' },
      draft: { type: 'boolean', default: false }, concurrency: { type: 'string' },
    },
  });
  const { storyboard, cut, out, draft } = values;
  if (!storyboard || !out || (cut !== 'landscape' && cut !== 'portrait')) throw new StoryboardError(USAGE);
  const concurrency = values.concurrency ? Number(values.concurrency) : Math.min(10, Math.max(1, Math.floor(os.cpus().length * 0.6)));
  if (!Number.isInteger(concurrency) || concurrency < 1) throw new StoryboardError(USAGE);

  const started = performance.now();
  const lap = () => ((performance.now() - started) / 1000).toFixed(1);
  const prepared = await prepare(storyboard);
  const stop = async () => { await prepared.close(); process.exit(130); };
  process.once('SIGINT', stop).once('SIGTERM', stop);
  try {
    const { props, root, workDir } = prepared;
    const timeline = buildTimeline(props.storyboard, cut as Cut);
    if (!timeline.shots.length) throw new StoryboardError(`No shot in this storyboard lists the "${cut}" cut`);
    console.log(`[${lap()} s] storyboard OK: ${timeline.shots.length} shots, ${(timeline.frames / timeline.fps).toFixed(2)} s, ${cut}${draft ? ', draft' : ''}`);

    const video = path.join(workDir, 'video.mp4');
    const sound = path.join(workDir, 'sound.m4a');
    const picture = async () => {
      const serveUrl = await bundle({ entryPoint: path.join(film, 'src/index.ts'), publicDir: path.join(film, 'public'), outDir: path.join(workDir, 'bundle') });
      const composition = await selectComposition({ serveUrl, id: cut, inputProps: props });
      console.log(`[${lap()} s] bundled, rendering ${composition.durationInFrames} frames with ${concurrency} tabs`);
      let shown = 0;
      await renderMedia({
        serveUrl, composition, inputProps: props, codec: 'h264', outputLocation: video, muted: true, concurrency,
        imageFormat: 'jpeg', jpegQuality: draft ? 70 : 92, scale: draft ? 0.5 : 1, crf: draft ? 28 : 18,
        x264Preset: draft ? 'veryfast' : 'medium', pixelFormat: 'yuv420p', colorSpace: 'bt709', timeoutInMilliseconds: 60_000,
        onProgress: ({ progress }) => {
          const step = Math.floor(progress * 10);
          if (step > shown) { shown = step; console.log(`[${lap()} s] picture ${step * 10}%`); }
        },
      });
    };
    const [, loudness] = await Promise.all([picture(), mixAudio(timeline, root, workDir, sound)]);
    const target = path.resolve(out);
    await mkdir(path.dirname(target), { recursive: true });
    const partial = path.join(path.dirname(target), `.${path.basename(target)}.partial.mp4`);
    try {
      await ffmpeg(['-i', video, '-i', sound, '-map', '0:v:0', '-map', '1:a:0', '-c', 'copy', '-movflags', '+faststart', '-metadata', `title=${props.storyboard.title}`, partial]);
      await rename(partial, target);
    } finally {
      await rm(partial, { force: true });
    }
    const { after } = loudness;
    console.log(`[${lap()} s] sound ${after.lufs} LUFS (target ${TARGET_LUFS}), true peak ${after.peakDb} dBFS`);
    if (Math.abs(after.lufs - TARGET_LUFS) > 1) console.warn('WARNING: the sound is more than 1 LU off the target; it is silent or has very sharp peaks');
    console.log(`[${lap()} s] wrote ${target}`);
  } finally {
    await prepared.close();
  }
};

main().then(
  () => process.exit(0),
  (e) => {
    console.error(e instanceof StoryboardError ? e.message : e);
    process.exit(1);
  },
);
