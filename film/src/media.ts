import type { Storyboard } from './schema.ts';

/** What the prepare step knows about each storyboard path. URLs point at the local media server. */
export type MediaInfo = {
  url: string; w: number; h: number;
  durS?: number; hasAudio?: boolean;
  backdropUrl?: string; // tiny pre-blurred copy
  calmUrl?: string; // softer still: the background behind text and rows of tall pictures
  thumbUrl?: string; // reduced copy for grids and walls
};
export type FilmProps = { storyboard: Storyboard; media: Record<string, MediaInfo> };
