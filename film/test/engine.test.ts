import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { after, before, test } from 'node:test';
import { generate } from '../fixtures/generate.ts';
import { jpegInfo } from '../scripts/jpeg.ts';
import { coverPlacement, eyeMatrix, eyeTargets, fillPlacement, gridLayout, isTallRow, linesBox, sideBox, tallRow, type Move } from '../src/geometry.ts';
import { parseStoryboard, type Cut, type Point } from '../src/schema.ts';
import { fitLines } from '../src/textfit.ts';
import { buildTimeline, musicGainAt, shotSeconds } from '../src/timeline.ts';

const film = path.resolve(import.meta.dirname, '..');
const read = (board = 'storyboard') => JSON.parse(readFileSync(path.join(film, `fixtures/${board}.json`), 'utf8'));
let tmp = '';
before(async () => { tmp = mkdtempSync(path.join(os.tmpdir(), 'gf-test-')); await generate(); });
after(() => rmSync(tmp, { recursive: true, force: true }));

/** Runs the real render command on a changed copy of the fixture; it must stop before rendering. */
const renderFails = (name: string, change: (sb: any) => void, expected: RegExp, board = 'storyboard') => {
  const sb = read(board);
  sb.media_root = path.join(film, 'fixtures/media');
  change(sb);
  const file = path.join(tmp, `${name}.json`);
  writeFileSync(file, JSON.stringify(sb));
  const r = spawnSync('node', ['scripts/render.ts', '--storyboard', file, '--cut', 'landscape', '--out', path.join(tmp, 'x.mp4')], { cwd: film, encoding: 'utf8' });
  assert.equal(r.status, 1);
  assert.match(r.stderr, expected);
  assert.doesNotMatch(r.stderr, /\n\s+at /, 'no stack trace');
  console.log(r.stderr.trim());
};

test('missing file names the chapter and shot', () =>
  renderFails('missing', (sb) => { sb.chapters[0].shots[1].src = 'proxies/none.jpg'; }, /chapter "ch1", shot 2 \(still\): file not found: proxies\/none\.jpg/));
test('unknown shot type names the chapter and shot', () =>
  renderFails('type', (sb) => { sb.chapters[1].shots[2].type = 'gird'; }, /chapter "ch2", shot 3 \(gird\): unknown shot type "gird"/));
test('malformed fields, all reported at once', () =>
  renderFails('fields', (sb) => {
    sb.chapters[0].shots[1].focus = [1.4, 0.3];
    sb.chapters[0].shots[2].captoin = 'x';
    sb.chapters[1].shots[2].srcs[1] = { src: 'proxies/s2.jpg', focus: [0.5] };
  }, /shot 2 \(still\): focus\.0[\s\S]*shot 3 \(still\)[\s\S]*captoin[\s\S]*ch2", shot 3 \(grid\): srcs\.1/));
test('clip longer than its file, and sound asked from a silent file', () =>
  renderFails('clip', (sb) => { sb.chapters[0].shots[4].in_s = 5; sb.chapters[1].shots[3].audio = true; }, /ch1", shot 5 \(clip\): in_s \+ dur_s[\s\S]*no audio track/));

test('layout fields: every "is an error" in the contract', () => {
  renderFails('layout-fields', (sb) => {
    const [pair, three, still] = sb.chapters[0].shots;
    delete three.srcs[1].poster;
    pair.stagger_s = 2.1; // the second cell would be there from 2.6 s on, of 5 s
    still.layout = 'full';
  }, /shot 1 \(grid\): stagger_s: the last cell[\s\S]*shot 2 \(grid\): srcs\.1: a video cell needs a "poster"[\s\S]*shot 3 \(still\): "lines" needs/, 'layouts');
  renderFails('layout-media', (sb) => {
    const [, , still, clip] = sb.chapters[0].shots;
    still.src = 'proxies/far.jpg';
    clip.lines = ['很长的一句话'.repeat(60)];
  }, /shot 3 \(still\): a side layout needs a tall picture, this one is 2048x1536[\s\S]*shot 4 \(clip\): "lines" do not fit/, 'layouts');
});

test('stagger limit is exact, and missing cell files are found', () => {
  const at = (stagger: number) => { const sb = read('layouts'); sb.chapters[0].shots[0].stagger_s = stagger; return parseStoryboard(sb).errors.length; };
  assert.deepEqual([at(2), at(2.01)], [0, 1]);
  renderFails('cell', (sb) => { sb.chapters[0].shots[1].srcs[1].poster = 'proxies/none.jpg'; }, /shot 2 \(grid\): file not found: proxies\/none\.jpg/, 'layouts');
});

test('a row of tall pictures: whole when it fits, equal gaps, inside the frame', () => {
  const frame = { w: 1920, h: 1080 };
  const P = { w: 1536, h: 2048 }, V = { w: 1080, h: 1920 }, slim = { w: 900, h: 2048 };
  for (const cells of [[P, P], [V, V, V], [P, V], [P, P, P], [P, V, slim], [slim, P, P]]) {
    assert.ok(isTallRow(cells, cells.length, 'landscape'));
    const row = tallRow(cells, frame);
    const gaps = row.slice(1).map((b, i) => b.x - row[i]!.x - row[i]!.w);
    assert.ok(gaps.every((g) => g === row[0]!.y), 'gaps equal the top margin');
    const right = frame.w - row.at(-1)!.x - row.at(-1)!.w;
    assert.ok(row[0]!.x >= 24 && Math.abs(row[0]!.x - right) <= 2, 'centred, off the frame edge');
    row.forEach((b, i) => {
      const share = b.w / ((b.h * cells[i]!.w) / cells[i]!.h);
      assert.ok(share > 0.7 && share <= 1);
      if (cells.length === 2) assert.ok(share > 0.998, 'two pictures are never cropped');
      for (const x of [0.12, 0.5, 0.88]) {
        const p = fillPlacement(cells[i]!, b, [x, 0.3], 'landscape', 1.035);
        const fx = p.x + x * cells[i]!.w * p.s, edge = Math.min(fx, b.w - fx) / (cells[i]!.w * p.s);
        assert.ok(edge >= 0.115, `focus ${x} is ${edge} from the cell edge`);
        assert.ok(p.x <= 0.01 && p.y <= 0.01 && p.x + cells[i]!.w * p.s >= b.w - 0.01 && p.y + cells[i]!.h * p.s >= b.h - 0.01, 'covers its cell');
      }
    });
  }
  assert.ok(!isTallRow([P, P, P], 2, 'landscape') && !isTallRow([P, { w: 4, h: 3 }], 2, 'landscape') && !isTallRow([P, P], 2, 'portrait'));
});

test('side text stays clear of the picture and the frame, and too much text is refused', () => {
  const frame = { w: 1920, h: 1080 }, img = { w: 1536, h: 2048 };
  for (const side of ['left', 'right'] as const) {
    const pic = sideBox(img, frame, side), words = linesBox(img, frame, side, 'landscape');
    assert.ok(words.x >= 100 && words.x + words.w <= 1820);
    assert.ok(side === 'left' ? words.x - pic.w >= 100 : pic.x - words.x - words.w >= 100);
  }
  const words = linesBox(img, { w: 1080, h: 1920 }, 'left', 'portrait');
  assert.ok(words.y >= 1280 && words.y + words.h < 1920, 'lower third');
  assert.equal(fitLines(['短'], words, 1), 58);
  assert.equal(fitLines(['长'.repeat(400)], words, 1), null);
});

test('timeline adds up and the portrait cut only has portrait shots', () => {
  const { storyboard: sb } = parseStoryboard(read());
  for (const cut of ['landscape', 'portrait'] as Cut[]) {
    const wanted = sb!.chapters.flatMap((c) => c.shots).filter((s) => (s.cuts ?? ['landscape']).includes(cut));
    const tl = buildTimeline(sb!, cut);
    assert.deepEqual(tl.shots.map((s) => s.shot), wanted);
    assert.ok(Math.abs(tl.frames / 30 - wanted.reduce((n, s) => n + shotSeconds(s), 0)) < 0.02);
    tl.shots.forEach((s, i) => i && assert.equal(s.from, tl.shots[i - 1]!.from + tl.shots[i - 1]!.dur));
  }
});

test('neighbouring chapters with the same track share one segment; ducking overlaps do not add up', () => {
  const raw = read();
  raw.chapters[1].music = 'm1';
  const tl = buildTimeline(parseStoryboard(raw).storyboard!, 'landscape');
  assert.equal(tl.music.length, 1);
  const seg = { ...tl.music[0]!, fadeInS: 0, fadeOutS: 0 };
  const c = { src: '', from: 300, dur: 90, inS: 0, gainDb: 0, duckDb: -12 };
  const db = (t: number) => 20 * Math.log10(musicGainAt(seg, [c, { ...c, from: 390 }], 30, t));
  assert.ok(Math.abs(db(5) - -6) < 1e-6);
  assert.ok(Math.abs(db(12.99) - -18) < 1e-6 && Math.abs(db(13.01) - -18) < 1e-6);
  assert.ok(Math.abs(db(17) - -6) < 1e-6);
});

test('moves never show past the image edge, and portrait crops keep the focus central', () => {
  const frame = { w: 1080, h: 1920 };
  for (const img of [{ w: 2048, h: 1536 }, { w: 1536, h: 2048 }, { w: 2048, h: 1152 }])
    for (const move of ['in', 'out', 'left', 'right', 'none'] as Move[])
      for (const focus of [[0.92, 0.3], [0.08, 0.8], [0.5, 0.5], [1, 0]] as Point[])
        for (let p = 0; p <= 1; p += 0.1) {
          const { x, y, s } = coverPlacement(img, frame, focus, move, 4, p, 'portrait');
          assert.ok(x <= 0.01 && y <= 0.01 && x + img.w * s >= frame.w - 0.01 && y + img.h * s >= frame.h - 0.01);
          // The extra zoom stops at 1.4x to stay sharp, so a focus within about 14% of the side
          // of an already tall photo cannot be brought further in.
          if (focus[0] === 1 || (img.w < img.h && focus[0] !== 0.5)) continue;
          const fx = (x + focus[0] * img.w * s) / frame.w, fy = (y + focus[1] * img.h * s) / frame.h;
          assert.ok(fx > 0.2 && fx < 0.8 && fy > 0.2 && fy < 0.8, `${JSON.stringify({ img, move, focus, p, fx, fy })}`);
        }
});

test('eye points land on their targets in either order', () => {
  const frame = { w: 1920, h: 1080 }, img = { w: 1536, h: 2048 };
  const eyes: [Point, Point] = [[0.41, 0.36], [0.58, 0.31]];
  const [a, b, c, d, e, f] = eyeMatrix(img, eyes, frame);
  assert.deepEqual(eyeMatrix(img, [eyes[1], eyes[0]], frame), [a, b, c, d, e, f]);
  eyes.forEach((p, i) => {
    const x = p[0] * img.w, y = p[1] * img.h, t = eyeTargets(frame)[i]!;
    assert.ok(Math.hypot(a * x + c * y + e - t[0], b * x + d * y + f - t[1]) < 1e-6);
  });
});

test('grid turns upright in the portrait cut', () => {
  assert.deepEqual(gridLayout(8, 4, 'landscape'), { cols: 4, rows: 2 });
  assert.deepEqual(gridLayout(8, 4, 'portrait'), { cols: 2, rows: 4 });
});

test('EXIF orientation swaps the size', async () => {
  const jpg = readFileSync(path.join(film, 'fixtures/media/proxies/far.jpg'));
  const exif = Buffer.from('ffe1002245786966000049492a00080000000100120103000100000006000000' + '00000000', 'hex');
  const file = path.join(tmp, 'turned.jpg');
  writeFileSync(file, Buffer.concat([jpg.subarray(0, 2), exif, jpg.subarray(2)]));
  assert.deepEqual(await jpegInfo(file), { w: 1536, h: 2048, orientation: 6 });
});
