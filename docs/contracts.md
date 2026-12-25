# Shared contracts (v1)

The three parts, `pipeline/`, `review/` and `film/`, share only the data described here. Change this file
first when a format changes; the tests compare the code with it.

## Paths

| Name | Value | Notes |
|---|---|---|
| `GF_DATA` | `~/Movies/growth-film` | All working data. Outside git. Override with the `GF_DATA` env var. |
| `NAS_ROOT` | `~/growth-film-originals` | Read-only SMB mount of the NAS share that holds the photos. Originals. Override with `NAS_ROOT`. |

`NAS_ROOT` is the same folder QuMagie indexed as `/share/CACHEDEV1_DATA/Multimedia/`. A QuMagie path
`Multimedia/pictures/2023/05/x.jpg` is `NAS_ROOT/pictures/2023/05/x.jpg`.

```
$GF_DATA/
  qumagie/db-orig/     pristine copy of the NAS media library data dir (MariaDB 10.11). Never open in place; copy first.
  qumagie/facedata/    copy of QuMagie face thumbnails, FaceThumb_<n>.jpg
  index.db             SQLite, schema below
  proxies/             downscaled stills, JPEG, long edge 2048, named <media_id>.jpg
  motion/              Live Photo motion files copied from the NAS unchanged, named <media_id>.mov
                       (fetched by pipeline/fetch.py; pipeline/clips.py normalizes them into clips/)
  clips/               trimmed video excerpts, named <clip_id>.mp4
  sheets/              contact sheets the owner has released for cloud AI viewing
  music/               audio files supplied by the owner
  out/                 renders
```

Originals under `NAS_ROOT/pictures/` are laid out as `YYYY/MM/YYYY-MM-DD HH.MM.SS.<ext>`; the file
name is the capture time. A Live Photo is a still plus a `.mov` with the same base name.

## Privacy rules (for every contributor and every AI agent)

1. The NAS is read-only. Never write, move or delete anything under `NAS_ROOT`.
2. All image, face, audio and transcription processing runs on this Mac. No photo, face crop,
   embedding, audio or transcript goes to any outside service or API.
3. A cloud AI model does not open, screenshot or otherwise look at any real photo, proxy,
   face thumbnail, video frame or rendered frame that contains real family media. It works on them
   with scripts and checks results by counts, sizes, hashes, dimensions and exit codes.
   The only real images a cloud model may view are files under `$GF_DATA/sheets/`.
4. For visual checks use synthetic fixtures (generated placeholder images and tone audio).
5. Keep reports aggregate: counts, group ids and group names are fine. Do not paste addresses, GPS
   coordinates, OCR text or transcripts into reports, commits or logs outside `GF_DATA`.
6. Nothing from `GF_DATA` or `NAS_ROOT` is ever committed to git.

## `index.db` (SQLite, WAL mode)

The pipeline writes every table except the two decision tables. The review page writes only the
decision tables. A pipeline re-run must never drop or rewrite the decision tables.

```sql
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
-- keys: schema_version ('1'), exported_at, child_birthday (ISO date, set later), qumagie_face_count

CREATE TABLE media (
  id INTEGER PRIMARY KEY,
  path TEXT NOT NULL UNIQUE,            -- relative to NAS_ROOT
  kind TEXT NOT NULL CHECK (kind IN ('photo','video','live')),  -- 'live' = still with a paired motion clip
  live_video_path TEXT,                 -- kind='live': the paired .mov, relative to NAS_ROOT
  taken_at TEXT NOT NULL,               -- ISO 8601 local time
  taken_src TEXT NOT NULL CHECK (taken_src IN ('filename','exif','qumagie','mtime')),
  width INTEGER, height INTEGER, duration_s REAL, bytes INTEGER,
  place TEXT,                           -- city or region label, may be NULL
  qumagie_id INTEGER,                   -- QuMagie row id, NULL when QuMagie never indexed the file
  dup_group INTEGER,                    -- similar/burst group id, NULL when alone
  proxy_path TEXT                       -- relative to GF_DATA, NULL until generated
);

CREATE TABLE face_groups (
  id INTEGER PRIMARY KEY,               -- QuMagie group id; ids >= 1000000 are local gap-fill groups
  name TEXT,                            -- name given in QuMagie, may be NULL
  face_count INTEGER NOT NULL,
  media_count INTEGER NOT NULL,
  first_taken_at TEXT, last_taken_at TEXT,
  cover_face_id INTEGER
);

CREATE TABLE faces (
  id INTEGER PRIMARY KEY,
  media_id INTEGER NOT NULL REFERENCES media(id),
  group_id INTEGER REFERENCES face_groups(id),   -- NULL when ungrouped
  x REAL, y REAL, w REAL, h REAL,       -- bbox, normalized 0..1 of the image; NULL when unknown
  thumb_path TEXT,                      -- relative to GF_DATA, e.g. qumagie/facedata/FaceThumb_123.jpg
  t_s REAL,                             -- video faces: time offset in seconds
  source TEXT NOT NULL CHECK (source IN ('qumagie','local'))
);

CREATE TABLE tags (
  media_id INTEGER NOT NULL REFERENCES media(id),
  tag TEXT NOT NULL, score REAL,
  source TEXT NOT NULL,                 -- 'qumagie' | 'local'
  PRIMARY KEY (media_id, tag, source)
);

CREATE TABLE scores (
  media_id INTEGER PRIMARY KEY REFERENCES media(id),
  sharpness REAL, face_quality REAL, smile REAL, child_face_area REAL, total REAL
);

CREATE TABLE clips (
  id INTEGER PRIMARY KEY,
  media_id INTEGER NOT NULL REFERENCES media(id),
  start_s REAL NOT NULL, end_s REAL NOT NULL,
  has_child INTEGER, audio_kind TEXT,   -- audio_kind: 'speech' | 'laugh' | 'ambient' | 'silent'
  speech_text TEXT, score REAL,
  clip_path TEXT                        -- relative to GF_DATA
);

CREATE TABLE candidates (
  media_id INTEGER REFERENCES media(id),
  clip_id INTEGER REFERENCES clips(id),
  age_month INTEGER NOT NULL,           -- months since child_birthday
  rank INTEGER NOT NULL,                -- 1 = best in its month
  sheet TEXT, sheet_cell TEXT           -- contact sheet file and cell label once laid out
);

-- Owner decisions. Written only by the review page.
CREATE TABLE group_decisions (
  group_id INTEGER PRIMARY KEY REFERENCES face_groups(id),
  role TEXT NOT NULL CHECK (role IN ('child','mom','dad','grandparent','family','other')),
  decided_at TEXT NOT NULL
);

CREATE TABLE media_decisions (
  media_id INTEGER NOT NULL REFERENCES media(id),
  decision TEXT NOT NULL CHECK (decision IN ('ban','no_ai','star','ok')),
  note TEXT, decided_at TEXT NOT NULL,
  PRIMARY KEY (media_id, decision)
);
-- ban   = never use
-- no_ai = may be used in the film, never placed on a sheet for cloud AI
-- star  = must use
-- ok    = the owner looked and it is fine; clears an automatic flag, does not force the still in
```

Notes on the QuMagie export:

- `face_groups.id` holds QuMagie's `ClusterId`. QuMagie has no group names, places or video faces,
  so `face_groups.name`, `media.place` and `faces.t_s` are NULL for QuMagie rows.
- `media.qumagie_id` is a picture id for `photo` and `live` and a video id for `video`; the two
  ranges overlap, so join on `kind` too.
- QuMagie never face-scanned HEIC or HEIF. Faces found on this Mac have `source='local'`, ids from
  1000000 up, and a crop at `$GF_DATA/local-faces/<face_id>.jpg` in `thumb_path`. A local face that
  matches a QuMagie group carries that group's id; unmatched local faces are clustered into local
  groups (ids from 1000000 up) or left with `group_id` NULL.
- A HEIC and a JPG of the same shot share one `dup_group`.
- The pipeline may keep private tables whose names start with `p_` (embeddings, benchmarks). Other
  tracks ignore them.

Sensitive scenes. Privacy rule: bath, unclothed and hospital photos
are not used by default. One shared table holds the automatic guess, made on this Mac only:

```sql
CREATE TABLE p_sensitive (
  media_id INTEGER PRIMARY KEY REFERENCES media(id),
  label TEXT NOT NULL CHECK (label IN ('none','bath','unclothed','medical')),  -- strongest label
  score REAL NOT NULL,                  -- 0..1 for that label
  flagged INTEGER NOT NULL,             -- 1 = hold back by default
  model TEXT NOT NULL, scored_at TEXT NOT NULL
);
```

- Written only by `pipeline/sensitive.py`. A photo with no row has not been looked at.
- `score.py select` and `sheets.py` leave out every media with `flagged=1`, and every media with no
  row once the table exists, unless the owner gave it `star`. The owner's `ban` and `no_ai` always win.
- It is a guess. It will miss some private pictures and flag some harmless ones.

The hold-back rule in full:

- `ok` clears an automatic flag. Unlike `star` it does not force the still into the film.
  `review/migrate_ok.py` adds the value to an older `index.db`.
- Hold-back rule, complete: a still is held back when it is flagged, or has no `p_sensitive` row once
  the table exists, unless the owner gave it `ok` or `star`. `ban` and `no_ai` always win. A still
  that has no proxy and so can never get a row is simply not selectable; it does not block `select`.
- The rule also covers the face-lapse picks: a held-back pick is replaced by the next good still of
  its month.
- The review page may read `p_sensitive` and `p_shortlist (media_id, age_month, rank, score, why)` to
  show the owner the held-back stills of the shortlist. It still writes only the two decision tables.
- `sensitive.py` may keep per-label scores in a private table so that thresholds can change without
  running the model again.

How strict the filter is:

- `flagged=1` only where the filter is confident. Everything else may be used and may go on a sheet
  for cloud AI, so the owner should look through the sheets before sharing them with any AI service.
- Whoever curates from the sheets leaves out any bath, unclothed or hospital photo the filter let through.
- `ban` and `no_ai` always win, and a still the filter has not scored is held back.

Several QuMagie groups can be the same child at different ages; the owner marks each of them
`role='child'`. "The child's faces" always means every face whose group has `role='child'`.

## `storyboard.json` (v1)

Written by hand or by an AI assistant after curation. Read by the film engine. One storyboard renders both cuts.

```json
{
  "version": 1,
  "title": "…",
  "fps": 30,
  "formats": {
    "landscape": { "width": 1920, "height": 1080 },
    "portrait":  { "width": 1080, "height": 1920 }
  },
  "media_root": "/path/to/growth-film-data",
  "music": [
    { "id": "m1", "src": "music/a.m4a", "gain_db": -6, "fade_in_s": 1, "fade_out_s": 3 }
  ],
  "chapters": [
    {
      "id": "ch1", "title": "第一章", "subtitle": "0–1 岁", "music": "m1",
      "shots": [
        { "type": "title", "text": "…", "sub": "…", "dur_s": 4 },
        { "type": "still", "src": "proxies/123.jpg", "dur_s": 4, "focus": [0.52, 0.38],
          "move": "in", "caption": "…", "age_label": "3 个月" },
        { "type": "live",  "src": "clips/45.mp4", "poster": "proxies/124.jpg", "dur_s": 3,
          "focus": [0.5, 0.4], "audio": false },
        { "type": "clip",  "src": "clips/46.mp4", "in_s": 0, "dur_s": 5.2, "focus": [0.5, 0.4],
          "audio": true, "audio_gain_db": 0, "duck_music_db": -12, "caption": "…" },
        { "type": "text",  "lines": ["…", "…"], "dur_s": 6, "bg": "black" },
        { "type": "burst", "srcs": ["proxies/1.jpg", "proxies/2.jpg"], "each_s": 0.35 },
        { "type": "grid",  "srcs": ["…"], "cols": 4, "dur_s": 5 },
        { "type": "face_lapse", "each_s": 0.9,
          "frames": [ { "src": "proxies/9.jpg", "eyes": [[0.41, 0.36], [0.58, 0.35]], "label": "1 个月" } ] },
        { "type": "wall",  "srcs": ["…"], "dur_s": 12, "end_text": "…" }
      ]
    }
  ]
}
```

Rules:

- `src` paths are relative to `media_root`.
- In `burst`, `grid` and `wall`, each `srcs` entry is either a path string or an object
  `{ "src": "…", "focus": [x, y] }`. A plain string means centre.
- `focus` is the child's face centre, normalized 0..1. It is the Ken Burns target and the centre of
  the 9:16 crop. Missing `focus` means centre.
- `move` is one of `in`, `out`, `left`, `right`, `none`. Default `in`.
- Every shot may carry `"cuts": ["landscape", "portrait"]`. Default is `["landscape"]`. The portrait
  cut is a short highlights version, so it renders only shots that list `portrait`.
- Every shot may carry `"transition": "cut" | "fade" | "dissolve"`. Default `dissolve` (0.4 s) for
  stills, `cut` inside a burst.
- A chapter's music plays under its shots. A `clip` with `audio: true` ducks the music by
  `duck_music_db`.
- `face_lapse` aligns every frame on the two eye points so the face stays put while it ages.
- Text is Simplified Chinese. Bundle an open-licence CJK font (LXGW WenKai or Source Han Serif).

### How the engine reads the format

- `transition` describes the way into a shot. Each shot owns exactly its `dur_s`; transitions never
  change the total length. The first shot comes up from black unless it is `cut`.
- Chapter `title` and `subtitle` are labels only and are not drawn. Use a `title` shot.
- Neighbouring chapters with the same `music` id play on without a restart. A track shorter than
  its chapter loops.
- `duck_music_db` defaults to -12. `live` with `audio: true` ducks like a `clip`.
- In landscape, a tall or square picture is shown whole on a blurred backdrop. Portrait always fills
  the frame around `focus`.
- `caption` and `age_label` also work on `live`, `burst` and `grid`. `bg` is `black` or `white`.
- A `live` shot longer than its motion settles on `poster`. A `clip` longer than its file is an error.
- Grid `cols` is for landscape; the portrait cut may swap rows and columns.
- Unknown fields are errors. `media_root` may be relative to the storyboard file.
- Clip levels are not evened out automatically; set `audio_gain_db` on quiet clips.

### Layouts for tall pictures in the landscape cut

Phone libraries are mostly portrait, so the landscape cut must not be a row of single tall pictures on
blurred backdrops. An older storyboard without these fields renders exactly as before.

- `grid` cells may move. A `srcs` entry may be `{ "src": "clips/45.mp4", "poster": "proxies/124.jpg", "focus": [x, y] }`.
  It plays without sound from its start and settles on `poster` when it is shorter than the shot.
  `poster` is required for a video cell. Still cells get a very slow push-in.
- `grid` takes `"stagger_s"` (default 0): each cell appears that long after the one before it. The
  last cell must be fully visible for at least half of `dur_s`; otherwise it is an error.
- `grid` takes `"portrait_as": "grid" | "sequence"` (default `grid`). With `sequence` the portrait cut
  shows the cells one after another, each filling the frame, for `dur_s` divided by the number of
  cells. The length of the shot is the same in both cuts.
- `still`, `live` and `clip` take `"layout": "full" | "side-left" | "side-right"` (default `full`) and
  `"lines": ["…", "…"]`. With a side layout the landscape cut shows the picture whole on that side
  at full height and sets `lines` in the free space on the other side, on a calm background taken
  from the picture. In the portrait cut the picture fills the frame and `lines` sit in the lower
  third, readable over any picture. `lines` without a side layout is an error, and so is a side
  layout for a picture that is wider than tall.
