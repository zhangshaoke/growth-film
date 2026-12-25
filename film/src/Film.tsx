import React from 'react';
import {
  AbsoluteFill, Audio, Easing, Freeze, Img, OffthreadVideo, Sequence, getRemotionEnvironment, interpolate, useCurrentFrame, useVideoConfig,
} from 'remotion';
import { FONT } from './font.ts';
import {
  WALL_START_ZOOM, containPlacement, coverPlacement, eyeMatrix, fillPlacement, gridLayout, isTallRow, linesBox, sideBox, tallRow,
  usesBackdrop, wallLayout, type Box, type Move, type Placement, type Size,
} from './geometry.ts';
import type { FilmProps, MediaInfo } from './media.ts';
import { CELL_FADE_S, cellOf, isVideo, refOf, sideOf, type Cut, type ImageRef, type Point, type ShotOf } from './schema.ts';
import { LETTER_SPACING, LINE_GAP, LINE_HEIGHT, blockWidth, fitLines } from './textfit.ts';
import { TRANSITION_S, buildTimeline, clipGainAt, musicGainAt, type PlacedShot } from './timeline.ts';

const CENTRE: Point = [0.5, 0.5];
const PAPER = '#f6f1e7';
const INK = '#2c2722';
const clampBoth = { extrapolateLeft: 'clamp', extrapolateRight: 'clamp' } as const;

type Ctx = { media: FilmProps['media']; cut: Cut; frame: Size; placed: PlacedShot };
const FilmContext = React.createContext<Ctx | null>(null);
const useFilm = () => React.useContext(FilmContext)!;
const useMedia = (src: string): MediaInfo => {
  const m = useFilm().media[src];
  if (!m) throw new Error(`No media info for ${src}`);
  return m;
};
/** 0..1 over the whole time the shot is on screen, including its tail under the next dissolve. */
const useProgress = () => {
  const { placed } = useFilm();
  return Math.min(1, useCurrentFrame() / Math.max(1, placed.dur + placed.tail - 1));
};

// ---------- pictures ----------

const placedStyle = (size: Size, p: Placement): React.CSSProperties => ({
  position: 'absolute', left: 0, top: 0, width: size.w, height: size.h, maxWidth: 'none',
  transformOrigin: '0 0', transform: `translate(${p.x}px, ${p.y}px) scale(${p.s})`, willChange: 'transform',
});

const Backdrop: React.FC<{ url?: string }> = ({ url }) =>
  url ? (
    <Img src={url} style={{ position: 'absolute', inset: 0, width: '100%', height: '100%', objectFit: 'cover', filter: 'brightness(0.55)' }} />
  ) : null;

/** Frames one picture or video: fills the frame around the focus, or sits whole on a backdrop. */
const Framed: React.FC<{
  info: MediaInfo; focus?: Point; move: Move; children: (style: React.CSSProperties) => React.ReactNode;
}> = ({ info, focus = CENTRE, move, children }) => {
  const { frame, cut, placed } = useFilm();
  const { fps } = useVideoConfig();
  const p = useProgress();
  const durS = placed.dur / fps;
  const whole = usesBackdrop(info, frame, cut);
  const place = whole
    ? containPlacement(info, frame, focus, move, durS, p)
    : coverPlacement(info, frame, focus, move, durS, p, cut);
  return (
    <AbsoluteFill style={{ backgroundColor: 'black', overflow: 'hidden' }}>
      {whole ? <Backdrop url={info.backdropUrl} /> : null}
      {children({ ...placedStyle(info, place), boxShadow: whole ? '0 0 90px rgba(0,0,0,0.45)' : undefined })}
    </AbsoluteFill>
  );
};

const Picture: React.FC<{ src: string; focus?: Point; move: Move }> = ({ src, focus, move }) => {
  const info = useMedia(src);
  return <Framed info={info} focus={focus} move={move}>{(style) => <Img src={info.url} style={style} />}</Framed>;
};

/** Plays from inS and holds the last source frame if the shot outlasts the source. */
const VideoFrames: React.FC<{ src: string; inS: number; audible: boolean; style: React.CSSProperties }> = ({ src, inS, audible, style }) => {
  const info = useMedia(src);
  const { placed } = useFilm();
  const { fps } = useVideoConfig();
  const lastFrame = Math.max(0, Math.floor(((info.durS ?? Infinity) - inS) * fps) - 2);
  const clip = { src, from: 0, dur: placed.dur, inS, gainDb: ('audio_gain_db' in placed.shot && placed.shot.audio_gain_db) || 0, duckDb: 0 };
  return (
    <Freeze frame={lastFrame} active={(f) => f > lastFrame}>
      <OffthreadVideo
        src={info.url} trimBefore={Math.round(inS * fps)} style={style}
        muted={!audible || getRemotionEnvironment().isRendering}
        volume={(f) => Math.min(1, Math.max(0, clipGainAt(clip, fps, f / fps)))}
      />
    </Freeze>
  );
};

const Footage: React.FC<{ src: string; inS: number; focus?: Point; audible: boolean }> = ({ src, inS, focus, audible }) => (
  <Framed info={useMedia(src)} focus={focus} move="none">
    {(style) => <VideoFrames src={src} inS={inS} audible={audible} style={style} />}
  </Framed>
);

const SETTLE_S = 0.6;
/**
 * A picture or a clip that fills a box around the focus. A clip that ends early melts into its poster
 * while it is still moving, and the poster then stays still. Must sit in a Sequence that starts with it.
 */
const Pane: React.FC<{ src: string; poster?: string; focus?: Point; box: Size; push?: number; inS?: number; audible?: boolean }> = ({
  src, poster, focus = CENTRE, box, push = 0, inS = 0, audible = false,
}) => {
  const info = useMedia(src);
  const { media, cut, placed } = useFilm();
  const { fps } = useVideoConfig();
  const f = useCurrentFrame();
  const p = useProgress();
  if (!isVideo(src)) return <Img src={info.url} style={placedStyle(info, fillPlacement(info, box, focus, cut, 1 + push * p))} />;
  const still = poster ? media[poster] : undefined;
  const end = Math.floor(((info.durS ?? Infinity) - inS) * fps) - 2;
  const settle = Math.min(SETTLE_S * fps, end / 2);
  const opacity = still && end < placed.dur + placed.tail ? interpolate(f, [end - settle, end], [0, 1], { ...clampBoth, easing: Easing.inOut(Easing.quad) }) : 0;
  return (
    <>
      {opacity < 1 ? <VideoFrames src={src} inS={inS} audible={audible} style={placedStyle(info, fillPlacement(info, box, focus, cut))} /> : null}
      {still && end < placed.dur + placed.tail ? <Img src={still.url} style={{ ...placedStyle(still, fillPlacement(still, box, focus, cut)), opacity }} /> : null}
    </>
  );
};

/** A quiet, dark wash of the picture's own colours. */
const Calm: React.FC<{ url?: string }> = ({ url }) => (
  <AbsoluteFill style={{ backgroundColor: '#14110f' }}>
    {url ? <Img src={url} style={{ width: '100%', height: '100%', objectFit: 'fill', opacity: 0.34 }} /> : null}
  </AbsoluteFill>
);

/** A cell in a grid or wall: fills its box around the focus. */
const Cell: React.FC<{ item: ImageRef; box: Size }> = ({ item, box }) => {
  const { src, focus = CENTRE } = refOf(item);
  const info = useMedia(src);
  const s = Math.max(box.w / info.w, box.h / info.h);
  const at = (f: number, full: number, view: number) => Math.min(0, Math.max(view - full, view / 2 - f * full));
  return (
    <Img
      src={info.thumbUrl ?? info.url}
      style={{
        position: 'absolute', width: info.w * s, height: info.h * s, maxWidth: 'none',
        left: at(focus[0], info.w * s, box.w), top: at(focus[1], info.h * s, box.h),
      }}
    />
  );
};

// ---------- words ----------

const useUnit = () => {
  const { frame } = useFilm();
  return Math.min(frame.w, frame.h) / 1080;
};
/** Largest size up to `base` at which the longest line fits in 84% of the width. */
const fitText = (lines: string[], base: number, width: number, minimum: number) => {
  const em = (t: string) => [...t].reduce((n, ch) => n + (ch.charCodeAt(0) < 0x2e80 ? 0.55 : 1), 0);
  return Math.max(minimum, Math.min(base, (width * 0.84) / Math.max(1, ...lines.map(em))));
};
const shadow = '0 2px 6px rgba(0,0,0,0.55), 0 0 28px rgba(0,0,0,0.45)';

const Labels: React.FC<{ caption?: string; age?: string; width?: number; shade?: boolean }> = ({ caption, age, width, shade = true }) => {
  const u = useUnit();
  const { frame, cut } = useFilm();
  const f = useCurrentFrame();
  const { fps } = useVideoConfig();
  const opacity = interpolate(f, [0.25 * fps, 0.75 * fps], [0, 1], clampBoth);
  const tall = cut === 'portrait';
  return (
    <AbsoluteFill style={{ fontFamily: FONT, color: 'white', opacity }}>
      {caption ? (
        <>
          {shade ? <div style={{ position: 'absolute', left: 0, right: 0, bottom: 0, height: '32%', background: 'linear-gradient(transparent, rgba(0,0,0,0.5))' }} /> : null}
          <div style={{
            position: 'absolute', left: '8%', right: '8%', bottom: tall ? '13%' : '7%', textAlign: 'center', whiteSpace: 'pre-wrap',
            textWrap: 'balance', fontSize: fitText([caption], 54 * u, width ?? frame.w, 44 * u), lineHeight: 1.45, letterSpacing: '0.04em', textShadow: shadow,
          }}>{caption}</div>
        </>
      ) : null}
      {age ? (
        <div style={{ position: 'absolute', left: tall ? '8%' : '5%', top: tall ? '9%' : '6.5%', fontSize: 42 * u, letterSpacing: '0.08em', textShadow: shadow }}>{age}</div>
      ) : null}
    </AbsoluteFill>
  );
};

const Rise: React.FC<{ delayS: number; children: React.ReactNode; style?: React.CSSProperties }> = ({ delayS, children, style }) => {
  const f = useCurrentFrame();
  const { fps } = useVideoConfig();
  const p = interpolate(f, [delayS * fps, (delayS + 0.9) * fps], [0, 1], { ...clampBoth, easing: Easing.out(Easing.cubic) });
  return <div style={{ ...style, opacity: p, transform: `translateY(${(1 - p) * 18}px)` }}>{children}</div>;
};

/** The text of a side layout. `size` comes from fitLines, so it is known to fit. */
const Lines: React.FC<{ lines: string[]; size: number; width: number; tall: boolean }> = ({ lines, size, width, tall }) => {
  const { placed } = useFilm();
  const { fps } = useVideoConfig();
  const step = Math.min(0.7, ((placed.dur / fps) * 0.4) / lines.length);
  return (
    <div style={{ maxWidth: width, fontFamily: FONT, color: PAPER, fontSize: size, lineHeight: LINE_HEIGHT, letterSpacing: `${LETTER_SPACING}em`, textAlign: tall ? 'center' : 'left', textShadow: tall ? shadow : '0 1px 10px rgba(0,0,0,0.35)' }}>
      {lines.map((line, i) => (
        <Rise key={i} delayS={0.35 + i * step} style={{ marginTop: i ? `${LINE_GAP}em` : 0, minHeight: `${LINE_HEIGHT}em`, textWrap: 'balance' }}>{line}</Rise>
      ))}
    </div>
  );
};

const centred: React.CSSProperties = { fontFamily: FONT, alignItems: 'center', justifyContent: 'center', textAlign: 'center' };

const Title: React.FC<{ shot: ShotOf<'title'> }> = ({ shot }) => {
  const u = useUnit();
  const { frame } = useFilm();
  return (
    <AbsoluteFill style={{ ...centred, backgroundColor: 'black', color: PAPER }}>
      <Rise delayS={0.3} style={{ maxWidth: '88%', whiteSpace: 'pre-wrap', textWrap: 'balance', fontSize: fitText(shot.text.split('\n'), 128 * u, frame.w, 72 * u), letterSpacing: '0.08em', lineHeight: 1.3 }}>{shot.text}</Rise>
      {shot.sub ? <Rise delayS={0.8} style={{ maxWidth: '84%', marginTop: 34 * u, fontSize: 52 * u, letterSpacing: '0.12em', color: '#cfc8ba', whiteSpace: 'pre-wrap' }}>{shot.sub}</Rise> : null}
    </AbsoluteFill>
  );
};

const TextCard: React.FC<{ shot: ShotOf<'text'> }> = ({ shot }) => {
  const u = useUnit();
  const { frame, placed } = useFilm();
  const { fps } = useVideoConfig();
  // All lines are in by 45% of the shot, so the last one can still be read.
  const step = Math.min(0.9, (placed.dur / fps) * 0.45 / shot.lines.length);
  const white = shot.bg === 'white';
  return (
    <AbsoluteFill style={{ ...centred, backgroundColor: white ? PAPER : 'black', color: white ? INK : PAPER }}>
      <div style={{ maxWidth: '86%', fontSize: fitText(shot.lines, 66 * u, frame.w, 50 * u), lineHeight: 1.9, letterSpacing: '0.05em' }}>
        {shot.lines.map((line, i) => <Rise key={i} delayS={0.2 + i * step} style={{ minHeight: '1.9em', textWrap: 'balance' }}>{line}</Rise>)}
      </div>
    </AbsoluteFill>
  );
};

// ---------- shots ----------

const Live: React.FC<{ shot: ShotOf<'live'> }> = ({ shot }) => {
  const info = useMedia(shot.src);
  const { fps } = useVideoConfig();
  const { placed } = useFilm();
  const f = useCurrentFrame();
  const end = Math.floor((info.durS ?? Infinity) * fps);
  const showPoster = shot.poster && end < placed.dur + placed.tail;
  return (
    <>
      <Footage src={shot.src} inS={0} focus={shot.focus} audible={Boolean(shot.audio)} />
      {showPoster ? (
        // The motion is over before the shot is: settle on the still.
        <AbsoluteFill style={{ opacity: interpolate(f, [end - 0.35 * fps, end], [0, 1], clampBoth) }}>
          <Picture src={shot.poster!} focus={shot.focus} move="none" />
        </AbsoluteFill>
      ) : null}
    </>
  );
};

const Burst: React.FC<{ shot: ShotOf<'burst'> }> = ({ shot }) => {
  const { fps } = useVideoConfig();
  const i = Math.min(shot.srcs.length - 1, Math.floor(useCurrentFrame() / (shot.each_s * fps) + 1e-6));
  const { src, focus } = refOf(shot.srcs[i]!);
  return <Picture src={src} focus={focus} move="none" />;
};

const CELL_PUSH = 0.035;
const SIDE_PUSH = 0.025;

/** Mounts a cell when it appears, so a clip starts playing from its first frame as it fades in. */
const MovingCell: React.FC<{ item: ReturnType<typeof cellOf>; box: Box; at: number }> = ({ item, box, at }) => {
  const film = useFilm();
  const { fps } = useVideoConfig();
  const { placed } = film;
  const dur = Math.max(1, placed.dur - at);
  return (
    <Sequence from={at} durationInFrames={dur + placed.tail} premountFor={fps}>
      <FilmContext.Provider value={{ ...film, placed: { ...placed, dur } }}>
        <FadeIn frames={at ? Math.round(CELL_FADE_S * fps) : 0} style={{ left: box.x, top: box.y, width: box.w, height: box.h }}>
          <Pane {...item} box={box} push={CELL_PUSH} />
        </FadeIn>
      </FilmContext.Provider>
    </Sequence>
  );
};
const FadeIn: React.FC<{ frames: number; style: React.CSSProperties; children: React.ReactNode }> = ({ frames, style, children }) => {
  const f = useCurrentFrame();
  const opacity = frames ? interpolate(f, [0, frames], [0, 1], { ...clampBoth, easing: Easing.inOut(Easing.quad) }) : 1;
  return <div style={{ position: 'absolute', overflow: 'hidden', ...style, opacity }}>{children}</div>;
};

/** The portrait cut's other reading of a grid: its cells one after another, each filling the frame. */
const CellSequence: React.FC<{ shot: ShotOf<'grid'> }> = ({ shot }) => {
  const film = useFilm();
  const { fps } = useVideoConfig();
  const { placed, frame } = film;
  const start = (i: number) => Math.round((placed.dur * i) / shot.srcs.length);
  const blend = Math.min(Math.round(TRANSITION_S * fps), Math.floor(placed.dur / shot.srcs.length / 2));
  return shot.srcs.map((r, i) => {
    const last = i === shot.srcs.length - 1;
    const own = { ...placed, dur: start(i + 1) - start(i), tail: last ? placed.tail : blend };
    return (
      <Sequence key={i} from={start(i)} durationInFrames={own.dur + own.tail} premountFor={fps}>
        <FilmContext.Provider value={{ ...film, placed: own }}>
          <FadeIn frames={i ? blend : 0} style={{ inset: 0 }}><Pane {...cellOf(r)} box={frame} push={0.06} /></FadeIn>
        </FilmContext.Provider>
      </Sequence>
    );
  });
};

const Grid: React.FC<{ shot: ShotOf<'grid'> }> = ({ shot }) => {
  const { media, frame, cut, placed } = useFilm();
  const { fps } = useVideoConfig();
  const f = useCurrentFrame();
  const n = shot.srcs.length;
  if (cut === 'portrait' && shot.portrait_as === 'sequence') return <CellSequence shot={shot} />;

  const cells = shot.srcs.map(cellOf);
  const at = (i: number) => Math.round(i * (shot.stagger_s ?? 0) * fps);
  const sizes = cells.map((c) => media[c.src]!);
  if (isTallRow(sizes, shot.cols, cut)) {
    return (
      <>
        <Calm url={sizes[0]!.calmUrl} />
        {tallRow(sizes, frame).map((box, i) => <MovingCell key={i} item={cells[i]!} box={box} at={at(i)} />)}
      </>
    );
  }

  const { cols, rows } = gridLayout(n, shot.cols, cut);
  const gap = Math.round(Math.min(frame.w, frame.h) * 0.014);
  const box = { w: (frame.w - gap * (cols + 1)) / cols, h: (frame.h - gap * (rows + 1)) / rows };
  if (shot.stagger_s !== undefined || shot.portrait_as !== undefined || cells.some((c) => c.poster)) {
    return (
      <AbsoluteFill style={{ backgroundColor: PAPER }}>
        {cells.map((c, i) => {
          const row = Math.floor(i / cols);
          const inRow = row === rows - 1 ? n - row * cols : cols; // a short last row is centred
          const x = (frame.w - inRow * box.w - (inRow - 1) * gap) / 2 + (i % cols) * (box.w + gap);
          return <MovingCell key={i} item={c} box={{ ...box, x, y: gap + row * (box.h + gap) }} at={at(i)} />;
        })}
      </AbsoluteFill>
    );
  }
  // A grid without any of the newer fields looks as it always has.
  const step = Math.min(0.12 * fps, (placed.dur * 0.4) / n);
  return (
    <AbsoluteFill style={{ backgroundColor: PAPER }}>
      <AbsoluteFill style={{ flexDirection: 'row', flexWrap: 'wrap', justifyContent: 'center', alignContent: 'center', gap }}>
        {shot.srcs.map((item, i) => {
          const p = interpolate(f, [i * step, i * step + 0.4 * fps], [0, 1], { ...clampBoth, easing: Easing.out(Easing.cubic) });
          return (
            <div key={i} style={{ position: 'relative', overflow: 'hidden', width: box.w, height: box.h, flexShrink: 0, opacity: p, transform: `scale(${0.94 + 0.06 * p})` }}>
              <Cell item={item} box={box} />
            </div>
          );
        })}
      </AbsoluteFill>
    </AbsoluteFill>
  );
};

/** One tall picture with words: beside it in landscape, over its lower third in the portrait cut. */
const SideShot: React.FC<{ shot: ShotOf<'still'> | ShotOf<'live'> | ShotOf<'clip'>; side: 'left' | 'right' }> = ({ shot, side }) => {
  const info = useMedia(shot.src);
  const { frame, cut } = useFilm();
  const u = useUnit();
  const words = linesBox(info, frame, side, cut);
  const size = shot.lines ? fitLines(shot.lines, words, u) : null;
  const text = size ? <Lines lines={shot.lines!} size={size} width={cut === 'portrait' ? words.w : blockWidth(shot.lines!, words, size)} tall={cut === 'portrait'} /> : null;
  if (cut === 'portrait') {
    return (
      <>
        <PlainShot shot={shot} />
        <AbsoluteFill style={{ background: text ? 'linear-gradient(transparent 48%, rgba(0,0,0,0.58) 72%, rgba(0,0,0,0.72))' : undefined }} />
        <div style={{ position: 'absolute', left: words.x, top: words.y, width: words.w, height: words.h, display: 'flex', flexDirection: 'column', justifyContent: 'center' }}>{text}</div>
        <SideLabels shot={shot} raise={text ? frame.h - words.y : 0} />
      </>
    );
  }
  const box = sideBox(info, frame, side);
  const move = shot.type === 'still' ? (shot.move ?? 'in') : 'none';
  const pane = { src: shot.src, focus: shot.focus, box, poster: shot.type === 'live' ? shot.poster : undefined };
  return (
    <>
      <Calm url={info.calmUrl} />
      <div style={{ position: 'absolute', overflow: 'hidden', left: box.x, top: box.y, width: box.w, height: box.h }}>
        <Pane {...pane} push={move === 'in' ? SIDE_PUSH : 0} inS={shot.type === 'clip' ? shot.in_s : 0} audible={shot.type !== 'still' && shot.audio} />
        <Labels caption={shot.caption} age={shot.age_label} width={box.w} />
      </div>
      <div style={{ position: 'absolute', left: words.x, top: words.y, width: words.w, height: words.h, display: 'flex', alignItems: 'center', justifyContent: 'center' }}>{text}</div>
    </>
  );
};
/** Portrait labels; a caption moves up so that it clears the lines below it. */
const SideLabels: React.FC<{ shot: ShotOf<'still'> | ShotOf<'live'> | ShotOf<'clip'>; raise: number }> = ({ shot, raise }) => {
  const { frame } = useFilm();
  return (
    <>
      <Labels age={shot.age_label} />
      {shot.caption ? <div style={{ position: 'absolute', inset: 0, bottom: raise ? raise - frame.h * 0.11 : 0 }}><Labels caption={shot.caption} shade={!raise} /></div> : null}
    </>
  );
};

const LapseFace: React.FC<{ frame: ShotOf<'face_lapse'>['frames'][number]; opacity: number }> = ({ frame: item, opacity }) => {
  const info = useMedia(item.src);
  const { frame } = useFilm();
  return (
    <AbsoluteFill style={{ opacity, backgroundColor: 'black', overflow: 'hidden' }}>
      <Backdrop url={info.backdropUrl} />
      <Img src={info.url} style={{ position: 'absolute', left: 0, top: 0, width: info.w, height: info.h, maxWidth: 'none', transformOrigin: '0 0', transform: `matrix(${eyeMatrix(info, item.eyes, frame).join(',')})` }} />
    </AbsoluteFill>
  );
};

const FaceLapse: React.FC<{ shot: ShotOf<'face_lapse'> }> = ({ shot }) => {
  const { fps } = useVideoConfig();
  const u = useUnit();
  const { cut } = useFilm();
  const t = useCurrentFrame() / (shot.each_s * fps) + 1e-6;
  const i = Math.min(shot.frames.length - 1, Math.floor(t));
  const current = shot.frames[i]!;
  const mix = i === 0 ? 1 : interpolate(t - i, [0, 0.35], [0, 1], clampBoth);
  return (
    <>
      {mix < 1 ? <LapseFace key={i - 1} frame={shot.frames[i - 1]!} opacity={1} /> : null}
      <LapseFace key={i} frame={current} opacity={mix} />
      {current.label ? (
        <div style={{ position: 'absolute', left: 0, right: 0, bottom: cut === 'portrait' ? '13%' : '7%', textAlign: 'center', fontFamily: FONT, fontSize: 58 * u, letterSpacing: '0.08em', color: 'white', textShadow: shadow }}>{current.label}</div>
      ) : null}
    </>
  );
};

const Wall: React.FC<{ shot: ShotOf<'wall'> }> = ({ shot }) => {
  const { frame, placed } = useFilm();
  const { fps } = useVideoConfig();
  const u = useUnit();
  const f = useCurrentFrame();
  const { cols, rows } = wallLayout(shot.srcs.length, frame);
  const box = { w: frame.w / cols, h: frame.h / rows };
  const zoom = interpolate(f, [0, placed.dur * 0.65], [WALL_START_ZOOM, 1], { ...clampBoth, easing: Easing.inOut(Easing.cubic) });
  const words = shot.end_text ? interpolate(f, [placed.dur * 0.6, placed.dur * 0.6 + fps], [0, 1], clampBoth) : 0;
  return (
    <AbsoluteFill style={{ backgroundColor: 'black', overflow: 'hidden' }}>
      <AbsoluteFill style={{ transform: `scale(${zoom})`, willChange: 'transform' }}>
        {Array.from({ length: cols * rows }, (_, i) => (
          // The last row is filled up by starting over from the first picture.
          <div key={i} style={{ position: 'absolute', overflow: 'hidden', left: (i % cols) * box.w + 1, top: Math.floor(i / cols) * box.h + 1, width: box.w - 2, height: box.h - 2 }}>
            <Cell item={shot.srcs[i % shot.srcs.length]!} box={{ w: box.w - 2, h: box.h - 2 }} />
          </div>
        ))}
      </AbsoluteFill>
      <AbsoluteFill style={{ backgroundColor: 'black', opacity: words * 0.62 }} />
      <AbsoluteFill style={{ ...centred, color: PAPER, opacity: words }}>
        <div style={{ maxWidth: '86%', whiteSpace: 'pre-wrap', textWrap: 'balance', fontSize: fitText((shot.end_text ?? '').split('\n'), 92 * u, frame.w, 60 * u), lineHeight: 1.6, letterSpacing: '0.06em', textShadow: shadow }}>{shot.end_text}</div>
      </AbsoluteFill>
    </AbsoluteFill>
  );
};

const PlainShot: React.FC<{ shot: PlacedShot['shot'] }> = ({ shot }) => {
  switch (shot.type) {
    case 'title': return <Title shot={shot} />;
    case 'still': return <Picture src={shot.src} focus={shot.focus} move={shot.move ?? 'in'} />;
    case 'live': return <Live shot={shot} />;
    case 'clip': return <Footage src={shot.src} inS={shot.in_s ?? 0} focus={shot.focus} audible={Boolean(shot.audio)} />;
    case 'text': return <TextCard shot={shot} />;
    case 'burst': return <Burst shot={shot} />;
    case 'grid': return <Grid shot={shot} />;
    case 'face_lapse': return <FaceLapse shot={shot} />;
    case 'wall': return <Wall shot={shot} />;
  }
};

const ShotFrame: React.FC = () => {
  const { placed } = useFilm();
  const f = useCurrentFrame();
  const { shot, dur, fadeIn, fadeOut } = placed;
  const side = sideOf(shot);
  const inP = fadeIn ? Math.min(1, (f + 1) / (fadeIn + 1)) : 1;
  const outP = fadeOut ? Math.min(1, Math.max(0, (dur - f) / (fadeOut + 1))) : 1;
  return (
    <AbsoluteFill style={{ opacity: inP * outP }}>
      {side && 'src' in shot ? <SideShot shot={shot} side={side} /> : <PlainShot shot={shot} />}
      {!side && ('caption' in shot || 'age_label' in shot) ? <Labels caption={shot.caption} age={shot.age_label} /> : null}
    </AbsoluteFill>
  );
};

export const Film: React.FC<FilmProps & { cut: Cut }> = ({ storyboard, media, cut }) => {
  const { width: w, height: h, fps } = useVideoConfig();
  const timeline = React.useMemo(() => buildTimeline(storyboard, cut), [storyboard, cut]);
  const frame = React.useMemo(() => ({ w, h }), [w, h]);
  return (
    <AbsoluteFill style={{ backgroundColor: 'black' }}>
      {timeline.shots.map((placed) => (
        <Sequence key={placed.key} from={placed.from} durationInFrames={placed.dur + placed.tail} premountFor={fps} name={`${storyboard.chapters[placed.chapter]!.id} #${placed.index + 1} ${placed.shot.type}`}>
          <FilmContext.Provider value={{ media, cut, frame, placed }}><ShotFrame /></FilmContext.Provider>
        </Sequence>
      ))}
      {/* Renders are silent: scripts/mix.ts builds the final sound from the same timeline and gains. */}
      {getRemotionEnvironment().isRendering
        ? null
        : timeline.music.map((m) => (
            <Sequence key={`${m.id}-${m.from}`} from={m.from} durationInFrames={m.dur} name={`music ${m.id}`} layout="none">
              <Audio loop src={media[m.src]!.url} volume={(f) => Math.min(1, musicGainAt(m, timeline.clips, fps, (m.from + f) / fps))} />
            </Sequence>
          ))}
    </AbsoluteFill>
  );
};
