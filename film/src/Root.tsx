import React from 'react';
import { Composition, type CalculateMetadataFunction } from 'remotion';
import { Film } from './Film.tsx';
import type { FilmProps } from './media.ts';
import type { Cut } from './schema.ts';
import { buildTimeline } from './timeline.ts';

const metadata = (cut: Cut): CalculateMetadataFunction<FilmProps> => ({ props }) => {
  const { width, height } = props.storyboard.formats[cut];
  // Studio needs at least one frame, even when no shot is marked for this cut.
  return { width, height, fps: props.storyboard.fps, durationInFrames: Math.max(1, buildTimeline(props.storyboard, cut).frames) };
};
const Landscape: React.FC<FilmProps> = (p) => <Film {...p} cut="landscape" />;
const Portrait: React.FC<FilmProps> = (p) => <Film {...p} cut="portrait" />;

const empty: FilmProps = {
  media: {},
  storyboard: {
    version: 1, title: '', fps: 30, media_root: '.', music: [], chapters: [{ id: 'empty', shots: [] }],
    formats: { landscape: { width: 1920, height: 1080 }, portrait: { width: 1080, height: 1920 } },
  },
};

export const Root: React.FC = () => (
  <>
    <Composition id="landscape" component={Landscape} calculateMetadata={metadata('landscape')} defaultProps={empty} width={1920} height={1080} fps={30} durationInFrames={1} />
    <Composition id="portrait" component={Portrait} calculateMetadata={metadata('portrait')} defaultProps={empty} width={1080} height={1920} fps={30} durationInFrames={1} />
  </>
);
