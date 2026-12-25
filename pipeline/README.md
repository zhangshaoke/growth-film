# pipeline

```sh
cd pipeline
uv sync
.venv/bin/python scan.py              # list NAS_ROOT into media (about 30 s)
./qumagie_db.sh start                 # copies db-orig to db-work on first use
.venv/bin/python qumagie_export.py    # faces, groups, tags, similar groups, sizes
./qumagie_db.sh stop                  # db-work can be deleted afterwards
.venv/bin/python verify.py            # checks plus the report tables
.venv/bin/pytest
```

Faces in the stills QuMagie never scanned (models: `LICENSE-NOTES.md`):

```sh
.venv/bin/python gapfill.py proxies   # needs the NAS
.venv/bin/python gapfill.py detect
.venv/bin/python gapfill.py refs      # needs the NAS
.venv/bin/python gapfill.py thumbs    # stands in for reference photos that could not be read
.venv/bin/python gapfill.py evaluate
.venv/bin/python gapfill.py assign    # run again after the owner changes child, mom or dad roles
.venv/bin/python video_bench.py       # needs the NAS; measures only
```

Choosing stills (all local except `fetch.py run`):

```sh
.venv/bin/python score.py first       # pool, first score, shortlist, face-lapse picks
.venv/bin/python fetch.py plan
.venv/bin/python fetch.py run         # needs the NAS; exit 2 means it went away, run it again
.venv/bin/python score.py refine      # second score from the proxies
.venv/bin/python score.py compare
.venv/bin/python score.py lapse       # face-lapse picks without held-back stills; --dry-run only counts
.venv/bin/python score.py select      # writes candidates; --dry-run only counts
.venv/bin/python sheets.py            # writes $GF_DATA/sheets/, which cloud AI may view
```

Event sheets (birthdays, big days, group pictures, the time before the birth), separate from `candidates`:

```sh
.venv/bin/python events.py plan
.venv/bin/python events.py fetch              # needs the NAS; `fetch birthday` brings only the birthdays
.venv-sensitive/bin/python sensitive.py run --all
.venv-sensitive/bin/python events.py rank
.venv/bin/python events.py select             # --dry-run only counts
.venv-sensitive/bin/python events.py check    # documents and empty scenes; without it birthday and before cells stay blank
.venv/bin/python events.py sheets             # event-NNN.jpg and event-index.tsv; `sheets 1 2` only those pages
.venv/bin/python events.py motion             # needs the NAS; writes live-ids-events.txt
```

Afterwards `score.py select` would also choose from the new proxies and so change the monthly cells.

The birthday is `meta.child_birthday`. After changing it, run `score.py first` and everything below it again.
After the flags in `p_sensitive` or the owner's decisions change, run `score.py lapse`, `score.py select` and `sheets.py` again.

Each step skips finished work. Give a number of seconds as a second argument to stop early.

All writers are safe to re-run and never change `group_decisions` or `media_decisions`.
`QUMAGIE_SCHEMA.md` describes the source tables.

Video excerpts with the child (own environment, because `uv sync` would remove its packages):

```sh
uv venv --python 3.12 .venv-video && uv pip install -p .venv-video -r requirements-video.txt
.venv-video/bin/python video_plan.py                      # ranks the videos; no NAS
.venv-video/bin/python video_scan.py --budget 7200        # needs the NAS; spans with the child, kind of sound
.venv-video/bin/python clips.py live --ids FILE           # Live Photo motion from $GF_DATA/motion; no NAS
.venv-video/bin/python clips.py choose                    # needs the NAS; excerpts and transcripts into `clips`
.venv-video/bin/python clips.py cut                       # needs the NAS; files into $GF_DATA/clips
.venv-video/bin/python clip_sheets.py                     # contact sheets of the cut excerpts; no NAS
.venv-video/bin/python verify_video.py
for t in format scan sound sheets; do .venv-video/bin/pytest -q tests/test_video_$t.py; done
```

Each step can be stopped and started again. `focus` for a storyboard shot is `focus_x`, `focus_y` in `p_video_clip`.
The Whisper files are made once, see `LICENSE-NOTES.md`.
