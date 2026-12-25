# /// script
# requires-python = ">=3.12,<3.13"
# dependencies = ["pillow==12.0.0"]
# ///
"""Build a synthetic GF_DATA folder: coloured tiles with labels, no real media.

  uv run review/fixtures/make_fixture.py [--out DIR] [--faces 3200] [--held 300] [--empty-candidates]

Prints the folder. The schema is read from docs/contracts.md so the fixture cannot drift from it.
"""

import argparse
import colorsys
import random
import re
import sqlite3
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

sys.path.append(str(Path(__file__).resolve().parents[1]))
from migrate_ok import migrate  # noqa: E402

CONTRACT = Path(__file__).resolve().parents[2] / "docs" / "contracts.md"
MONTHS = [(2018 + (7 + i) // 12, (7 + i) % 12 + 1) for i in range(48)]  # 2018-08 .. 2022-07
GAP = {20, 21}  # months without any child face, so the timeline shows a gap


def schema():
    text = CONTRACT.read_text()
    main = re.search(r"## `index\.db`.*?```sql\n(.*?)```", text, re.S)[1]
    sensitive = re.search(r"CREATE TABLE p_sensitive .*?\);\n", text, re.S)[0]
    # The contract lists the columns of p_shortlist but not its full definition.
    return main + sensitive + """CREATE TABLE p_shortlist (
      media_id INTEGER PRIMARY KEY, age_month INTEGER NOT NULL, rank INTEGER NOT NULL, score REAL, why TEXT NOT NULL);"""


def tile(path, size, hue, label, grain=None):
    colour = tuple(int(c * 255) for c in colorsys.hsv_to_rgb(hue % 1, 0.45, 0.8))
    image = Image.new("RGB", size, colour)
    if grain:  # photo-like detail, so decoding costs about as much as a real photo
        image = Image.blend(image, grain, 0.25)
    draw = ImageDraw.Draw(image)
    w, h = size
    draw.ellipse((w * 0.3, h * 0.12, w * 0.7, h * 0.12 + w * 0.4), fill=tuple(min(255, c + 40) for c in colour))
    draw.text((w / 2, h * 0.78), label, fill="white", anchor="mm", font=ImageFont.load_default(min(w, h) // 7))
    image.save(path, quality=80)


def group_plan(faces):
    """(name, first month, last month, face count) for 60 groups, scaled to the wanted total."""
    plan = [(None, i * 4, min(i * 4 + 5, 47), 150 - i * 4) for i in range(12)]  # the child, split by age
    plan[11] = ("小宝", 40, 47, 260)
    plan += [("妈妈", 0, 47, 380), ("爸爸", 0, 47, 260), (None, 0, 47, 120), (None, 3, 40, 90)]
    plan += [(None, i % 40, min(i % 40 + 9, 47), 12 + i) for i in range(29)]
    small = [(None, i * 3, i * 3 + 1, 1 + i % 4) for i in range(15)]
    scale = max(1, (faces - sum(p[3] for p in small)) / sum(p[3] for p in plan))
    return [(n, a, b, int(c * scale) + 1) for n, a, b, c in plan] + small


def build(out, faces=3200, candidates=300, held=60):
    rng = random.Random(7)
    for folder in ("qumagie/facedata", "proxies", "clips", "sheets", "music", "out"):
        (out / folder).mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(out / "index.db")
    db.execute("PRAGMA journal_mode=WAL")
    db.executescript(schema())
    migrate(out / "index.db")
    db.executemany("INSERT INTO meta VALUES (?, ?)", [("schema_version", "1"), ("exported_at", "2022-08-01T00:00:00")])

    media = []  # (id, month index)
    by_month = {i: [] for i in range(48)}

    def add_media(mi):
        media_id = len(media) + 1
        y, m = MONTHS[mi]
        kind = "video" if media_id % 9 == 0 else "live" if media_id % 5 == 0 else "photo"
        taken = f"{y}-{m:02d}-{rng.randint(1, 28):02d}T{rng.randint(7, 21):02d}:{rng.randint(0, 59):02d}:{rng.randint(0, 59):02d}"
        db.execute(
            "INSERT INTO media (id, path, kind, taken_at, taken_src, width, height) VALUES (?, ?, ?, ?, ?, 4000, 3000)",
            (media_id, f"pictures/{y}/{m:02d}/fixture-{media_id}.jpg", kind, taken, "mtime" if media_id % 50 == 0 else "filename"),
        )
        media.append((media_id, mi))
        by_month[mi].append(media_id)
        return media_id

    face_id = 0
    for g, (name, first, last, count) in enumerate(group_plan(faces), start=1):
        months = [i for i in range(first, last + 1) if not (g <= 12 and i in GAP)]
        db.execute("INSERT INTO face_groups (id, name, face_count, media_count) VALUES (?, ?, 0, 0)", (g, name))
        for _ in range(count):
            mi = rng.choice(months)
            # Some faces share a photo with another person, so photo and face counts differ.
            media_id = rng.choice(by_month[mi]) if by_month[mi] and rng.random() < 0.3 else add_media(mi)
            face_id += 1
            thumb = f"qumagie/facedata/FaceThumb_{face_id}.jpg"
            y, m = MONTHS[mi]
            tile(out / thumb, (160, 160), g * 0.618, f"{g}: {y % 100}-{m:02d}")
            db.execute(
                "INSERT INTO faces (id, media_id, group_id, x, y, w, h, thumb_path, source) VALUES (?,?,?,.4,.3,.2,.2,?,'qumagie')",
                (face_id, media_id, g, thumb),
            )
    db.execute("""UPDATE face_groups SET
        face_count = (SELECT count(*) FROM faces WHERE group_id = face_groups.id),
        media_count = (SELECT count(DISTINCT media_id) FROM faces WHERE group_id = face_groups.id),
        cover_face_id = (SELECT min(id) FROM faces WHERE group_id = face_groups.id),
        first_taken_at = (SELECT min(taken_at) FROM faces JOIN media m ON m.id = media_id WHERE group_id = face_groups.id),
        last_taken_at = (SELECT max(taken_at) FROM faces JOIN media m ON m.id = media_id WHERE group_id = face_groups.id)""")
    db.execute("INSERT INTO meta VALUES ('qumagie_face_count', ?)", (str(face_id),))

    kinds = dict(db.execute("SELECT id, kind FROM media"))
    used = set()
    for n in range(candidates):
        mi = n % 48
        media_id = next((i for i in by_month[mi] if i not in used), None) or add_media(mi)
        used.add(media_id)
        clip_id = None
        if kinds.get(media_id) == "video":
            clip_id = db.execute("INSERT INTO clips (media_id, start_s, end_s) VALUES (?, 1, 5)", (media_id,)).lastrowid
        elif n % 11:  # videos and every 11th still stay without a proxy
            proxy = f"proxies/{media_id}.jpg"
            tile(out / proxy, (1536, 2048) if n % 4 == 0 else (2048, 1536), media_id * 0.618, f"{MONTHS[mi][0]}-{MONTHS[mi][1]:02d}  #{n + 1}")
            db.execute("UPDATE media SET proxy_path = ? WHERE id = ?", (proxy, media_id))
        db.execute("INSERT INTO candidates (media_id, clip_id, age_month, rank) VALUES (?, ?, ?, ?)",
                   (None if clip_id else media_id, clip_id, mi, n // 48 + 1))

    # Shortlist: `held` flagged stills, more of them in the first months, and one unflagged still per month.
    grain = Image.effect_noise((2048, 1536), 60).convert("RGB")
    labels = ["unclothed"] * 5 + ["medical"] * 2 + ["bath"]
    for n in range(held + 48):
        flagged = n < held
        mi = min(n % 48, n // 7 % 48) if flagged else n - held
        media_id = add_media(mi)
        proxy = f"proxies/{media_id}.jpg"
        db.execute("UPDATE media SET kind = 'photo', proxy_path = ? WHERE id = ?", (proxy, media_id))
        if flagged:
            tile(out / proxy, (2048, 1536), media_id * 0.618, f"{mi} M  #{n + 1}", grain)
        db.execute("INSERT INTO p_shortlist VALUES (?, ?, ?, 0.5, 'fixture')", (media_id, mi, held - n if flagged else 999))
        db.execute("INSERT INTO p_sensitive VALUES (?, ?, 0.7, ?, 'fixture', '2022-08-01T00:00:00')",
                   (media_id, labels[n % 8] if flagged else "none", int(flagged)))
    db.commit()
    db.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path)
    parser.add_argument("--faces", type=int, default=3200)
    parser.add_argument("--held", type=int, default=300)
    parser.add_argument("--empty-candidates", action="store_true")
    args = parser.parse_args()
    if args.out and args.out.exists() and any(args.out.iterdir()):
        parser.error("--out must be a new or empty folder")
    out = args.out or Path(tempfile.mkdtemp(prefix="gf-review-fixture-"))
    build(out, args.faces, 0 if args.empty_candidates else 300, args.held)
    print(out)
