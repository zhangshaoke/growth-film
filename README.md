# growth-film

[中文说明](README.zh-CN.md)

Turn a family photo library into a film about a child growing up. It finds the child's photos and videos on your own
Mac, helps you pick the best ones for every month of age, and renders a storyboard to a 16:9 film and a 9:16 highlights cut.

![A tall picture with words beside it, from the synthetic test film](docs/images/side-layout.png)

## Parts

| Folder | What it does | Works on its own |
|---|---|---|
| `film/` | Renders a `storyboard.json` with [Remotion](https://www.remotion.dev): slow moves, clips with sound, grids, an eye-aligned face time-lapse, a photo wall, music that ducks under speech | yes |
| `review/` | Local web page (in Chinese) to mark which face groups are the child, and to ban or star pictures | with an `index.db`, or the synthetic fixture |
| `pipeline/` | Indexes the library, matches faces, scores stills, cuts video excerpts, lays out contact sheets | needs a QNAP QuMagie database |

The parts share two formats, `index.db` and `storyboard.json`, described in [docs/contracts.md](docs/contracts.md).
Writing the storyboard is up to you, or to an AI assistant that you show the contact sheets.

## Try it without any photos

Needs macOS, Node 22.18+, pnpm, [uv](https://docs.astral.sh/uv/) and `brew install ffmpeg`.

```sh
cd film && pnpm install && pnpm fixtures
pnpm render --storyboard fixtures/storyboard.json --cut landscape --draft --out /tmp/growth-film.mp4

cd .. && uv run review/fixtures/make_fixture.py --out /tmp/gf-fixture
GF_DATA=/tmp/gf-fixture review/run.sh
```

## Use it with your library

1. Mount the originals **read-only** and put a copy of the QuMagie database and face thumbnails under `$GF_DATA/qumagie/`,
   as laid out in [docs/contracts.md](docs/contracts.md).
2. Get the models listed in [pipeline/LICENSE-NOTES.md](pipeline/LICENSE-NOTES.md) into `$GF_DATA/models/`.
3. Set the variables below and run `scan.py`. Then set the birthday:
   `sqlite3 "$GF_DATA/index.db" "INSERT OR REPLACE INTO meta VALUES ('child_birthday', 'YYYY-MM-DD')"`
4. Follow [pipeline/README.md](pipeline/README.md). Mark the child's face groups in `review/` when `gapfill.py` is done.
5. Write `storyboard.json` and render it, see [film/README.md](film/README.md).

| Variable | Default | Meaning |
|---|---|---|
| `GF_DATA` | `~/Movies/growth-film` | Working data and results, outside git |
| `NAS_ROOT` | `~/growth-film-originals` | The originals. Photos are expected in `pictures/` |
| `GF_VIDEO_FOLDER`, `GF_ALBUM_FOLDER` | `videos`, `albums` | Two more folders below `NAS_ROOT`. Both must exist, they may be empty |
| `GF_SKIP_DIRS` | none | More folder names to leave out, separated by `:` |
| `GF_TZ` | `Asia/Shanghai` | Time zone of the library |

## Privacy

- Originals are only read. Face matching, scoring and transcription run on your Mac.
- `$GF_DATA/sheets/` is the only folder meant to be shown to a cloud AI. Look through it first: the filter for private scenes is a guess.
- Never commit `GF_DATA`. Ask the people in the pictures before you publish a film.

## Limits

- Written for one family's library. Matching thresholds, monthly quotas and the four birthdays are constants in the code.
- macOS only: the pipeline uses its bulk directory listing, text recognition and audio encoder, and MLX for Whisper.

## Licence

The code is [MIT](LICENSE). Remotion has [its own licence](film/LICENSE-NOTES.md), free for individuals and small companies only.
The bundled LXGW WenKai font is under the [SIL OFL 1.1](film/public/fonts/OFL.txt). Models are not included.
