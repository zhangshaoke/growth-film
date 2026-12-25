# film

Renders `storyboard.json` (v1, see [docs/contracts.md](../docs/contracts.md)) to video. Needs Node 22.18+, pnpm
and `brew install ffmpeg`. Run everything from this folder.

```sh
pnpm install
pnpm render --storyboard <path> --cut landscape|portrait --out <file.mp4>   # add --draft for half size, --concurrency <n>
pnpm preview --storyboard <path>     # Remotion Studio, on this Mac only; add --port <n> or --no-open
pnpm test                            # logic and validation; writes the fixture media
pnpm check --dir <temp folder>       # renders the fixture in both cuts and measures the results; --board storyboard|layouts for one
pnpm bench --dir <temp folder>       # draft of a synthetic 13-minute, 300-shot film: time and memory
```

How it works: `scripts/prepare.ts` validates the storyboard and its files, makes small helper images in a temp
folder and serves only the listed files on 127.0.0.1. Remotion renders a silent picture. `scripts/mix.ts` mixes the
sound from the same timeline and brings it to -16 LUFS. The temp folder is deleted at the end.

- `src/timeline.ts`: shot timing, transitions, music and ducking. `src/geometry.ts`: crops, moves, eye alignment.
- `src/textfit.ts`: size of the text beside a picture. Text that cannot fit is a storyboard error.
- `src/Film.tsx`: one component per shot type. `src/schema.ts`: the storyboard format.
- `media_root` may be relative to the storyboard file; the fixture uses this.
- Unknown fields are errors, so that a typo does not silently change the film.
- Licences: [LICENSE-NOTES.md](LICENSE-NOTES.md)
