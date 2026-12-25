"""Contact sheets of the cut excerpts, for picking shots without opening a video. Runs on this Mac only.

  clip_sheets.py    score three frames of every cut excerpt with sensitive.py, then write
                    $GF_DATA/sheets/clip-001.jpg ... and clip-index.tsv

Each excerpt is one row: its frames at 10, 50 and 90 percent, shown whole, labelled with the clip id and nothing else.
Left out: an excerpt with a flagged or unscored frame, and every excerpt of a video (or of a byte-size copy of it) the
owner marked ban or no_ai. That is checked before drawing and again, with the database locked, before the pages appear.
Scores are kept, so a re-run only looks at new excerpts. No transcript goes into a page, the index or the output.
"""
import io
import json
import sys
from collections import Counter
from datetime import date

from PIL import Image, ImageDraw, ImageFont

import clips
import gapfill
import gfdb
import score
import sensitive
import video_media as media
import video_sound as sound

SCHEMA = """CREATE TABLE IF NOT EXISTS p_video_frames (  -- sensitive.py shares of the three sheet frames of a clip
  clip_id INTEGER PRIMARY KEY, start_s REAL NOT NULL, end_s REAL NOT NULL, scorer TEXT NOT NULL, shares TEXT NOT NULL)"""
AT = (0.1, 0.5, 0.9)
CELL, GAP, LABEL, PAGE = 400, 8, 30, 2000
HEAD = ("sheet", "clip_id", "media_id", "date", "age_month", "dur_s", "orientation", "audio_kind", "has_speech", "focus_x", "focus_y", "rms_db")


def excerpts(db) -> list[dict]:
    names = ("id", "media", "path", "start", "end", "kind", "speech", "fx", "fy", "taken")
    return [dict(zip(names, r)) for r in db.execute(
        """SELECT c.id, c.media_id, c.clip_path, c.start_s, c.end_s, c.audio_kind, c.speech_text IS NOT NULL, p.focus_x, p.focus_y, m.taken_at
           FROM clips c JOIN p_video_clip p ON p.clip_id=c.id JOIN media m ON m.id=c.media_id
           WHERE p.source='excerpt' AND c.clip_path IS NOT NULL ORDER BY m.taken_at, c.start_s, c.id""")]


def frames(e: dict) -> list[bytes]:
    """The three frames as PNG, long edge at most 1024."""
    out = []
    for share in AT:
        png = media.run([*media.FF, "-ss", f"{share * (e['end'] - e['start']):.3f}", "-i", gfdb.GF_DATA / e["path"], "-frames:v", "1",
                         "-vf", "scale=1024:1024:force_original_aspect_ratio=decrease", "-f", "image2pipe", "-c:v", "png", "-"], 60)
        if not png:
            raise media.BadMedia("no frame")
        out.append(png)
    return out


def look(db, scorer=None) -> int:
    """Score the excerpts that have no current score. Returns how many could not be scored."""
    done = set(db.execute("SELECT clip_id, start_s, end_s FROM p_video_frames WHERE scorer=?", (sensitive.SCORER,)))
    todo, bad = [e for e in excerpts(db) if (e["id"], e["start"], e["end"]) not in done], 0
    if not todo:
        return 0
    scorer = scorer or sensitive.Scorer()
    for n, e in enumerate(todo, 1):
        try:
            loaded = [scorer.load(f) for f in frames(e)]
        except media.BadMedia:
            loaded = [ValueError()]
        if any(isinstance(x, Exception) for x in loaded):
            bad += 1
            continue
        shares = [{k: p[k] for k in sensitive.LABELS} for p in scorer.scores(loaded)]
        gapfill.write(db, [("INSERT OR REPLACE INTO p_video_frames VALUES (?,?,?,?,?)", [(e["id"], e["start"], e["end"], sensitive.SCORER, json.dumps(shares))])])
        if n % 50 == 0:
            print(f"scored {n} of {len(todo)}", flush=True)
    return bad


def held(db) -> dict[int, str]:
    """clip id -> why it stays off the sheets, as decisions and thresholds are now."""
    size = {m: (b, d) if b and d else m for m, b, d in db.execute("SELECT id, bytes, duration_s FROM media WHERE kind='video'")}
    blocked = {size[m] for m, in db.execute("SELECT media_id FROM media_decisions WHERE decision IN ('ban','no_ai')") if m in size}
    shares = {(c, a, b): json.loads(s) for c, a, b, s in db.execute(
        "SELECT clip_id, start_s, end_s, shares FROM p_video_frames WHERE scorer=?", (sensitive.SCORER,))}
    out = {}
    for e in excerpts(db):
        got = shares.get((e["id"], e["start"], e["end"]))
        flags = [sensitive.verdict(p) for p in got or ()]
        if size[e["media"]] in blocked:
            out[e["id"]] = "ban or no_ai"
        elif not got or len(got) != len(AT):
            out[e["id"]] = "not looked at"
        elif hit := [f for f in flags if f[2]]:
            out[e["id"]] = "flagged: " + max(hit, key=lambda f: f[1])[0]
    return out


def row_image(e: dict) -> Image.Image:
    """Label and three whole frames. Only pixels are copied, so no metadata comes along."""
    cells = []
    for png in frames(e):
        with Image.open(io.BytesIO(png)) as im:
            im = im.convert("RGB")
        im.thumbnail((CELL, CELL), Image.Resampling.LANCZOS)
        cells.append(im)
    row = Image.new("RGB", (3 * CELL + 2 * GAP, LABEL + cells[0].height), "white")
    ImageDraw.Draw(row).text((4, LABEL // 2), str(e["id"]), "black", ImageFont.load_default(24), anchor="lm")
    for i, im in enumerate(cells):
        row.paste(im, (i * (CELL + GAP) + (CELL - im.width) // 2, LABEL))
    return row


def lay_out(rows) -> list[tuple[bytes, list[dict]]]:
    """(JPEG, its excerpts) per page of at most PAGE pixels height."""
    pages, now, height = [], [], 0

    def close():
        sheet, y = Image.new("RGB", (3 * CELL + 2 * GAP, height), "white"), 0
        for _, im in now:
            sheet.paste(im, (0, y))
            y += im.height + GAP
        data = io.BytesIO()
        sheet.save(data, "JPEG", quality=88)
        pages.append((data.getvalue(), [e for e, _ in now]))
    for e in rows:
        im = row_image(e)
        if now and height + im.height + GAP > PAGE:
            close()
            now, height = [], 0
        now.append((e, im))
        height += im.height + GAP
    if now:
        close()
    return pages


def index(db, pages) -> str:
    born = date.fromisoformat(db.execute("SELECT value FROM meta WHERE key='child_birthday'").fetchone()[0])
    lines = ["\t".join(HEAD)]
    for n, (_, rows) in enumerate(pages, 1):
        for e in rows:
            info = media.probe(gfdb.GF_DATA / e["path"])
            shape = "square" if abs(info.width - info.height) <= 0.02 * max(info.width, info.height) else "landscape" if info.width > info.height else "portrait"
            level = sound.level_db(media.audio(gfdb.GF_DATA / e["path"], info))
            lines.append("\t".join(map(str, (f"clip-{n:03d}.jpg", e["id"], e["media"], e["taken"][:10], score.age_month(e["taken"], born),
                         f"{e['end'] - e['start']:.2f}", shape, e["kind"], e["speech"], f"{e['fx']:.3f}", f"{e['fy']:.3f}", f"{level:.1f}"))))
    return "\n".join(lines) + "\n"


def build(db) -> int:
    """Returns how many excerpts are on the sheets."""
    out = gfdb.GF_DATA / "sheets"
    out.mkdir(exist_ok=True)
    for old in [*out.glob("clip-[0-9]*.jpg"), out / "clip-index.tsv"]:
        old.unlink(missing_ok=True)  # they may show something that has been blocked since

    def show():
        off = held(db)
        return [e for e in excerpts(db) if e["id"] not in off]

    while True:
        rows = show()
        pages = lay_out(rows)
        lines = index(db, pages)
        db.execute("BEGIN IMMEDIATE")
        try:
            if show() == rows:
                for n, (data, _) in enumerate(pages, 1):
                    (out / f"clip-{n:03d}.jpg").write_bytes(data)
                (out / "clip-index.tsv").write_text(lines)
                return len(rows)
        finally:
            db.execute("ROLLBACK")


def main() -> int:
    db = clips.open_db()
    db.execute(SCHEMA)
    bad = look(db)
    n = build(db)
    print(f"excerpts cut {len(excerpts(db))}, on sheets {n}, held back {dict(Counter(held(db).values()))}, "
          f"pages {len(list((gfdb.GF_DATA / 'sheets').glob('clip-[0-9]*.jpg')))}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
