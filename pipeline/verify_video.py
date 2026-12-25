"""Check the `clips` rows and files against docs/contracts.md. Exit code 1 when a check fails. Prints counts only."""
import sqlite3
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

from PIL import Image

import clip_sheets
import clips
import gapfill
import gfdb
import video_media as media


def verify(db) -> int:
    one = lambda q: db.execute(q).fetchone()[0]
    failed = 0

    def check(name, bad):
        nonlocal failed
        failed += bool(bad)
        print(f"{'FAIL' if bad else 'PASS'}: {name} ({bad} bad)")

    tables = {n for n, in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if missing := {"p_video_plan", "p_video_scan", "p_video_span", "p_video_clip"} - tables:
        print(f"note: not created yet: {sorted(missing)}")
    n = one("SELECT count(*) FROM clips")
    check(f"{n} clips: media row exists, 0 <= start < end", one(
        "SELECT count(*) FROM clips c LEFT JOIN media m ON m.id=c.media_id WHERE m.id IS NULL OR c.start_s<0 OR c.end_s<=c.start_s"))
    check("audio_kind and has_child hold contract values", one(
        "SELECT count(*) FROM clips WHERE audio_kind IS NULL OR audio_kind NOT IN ('speech','laugh','ambient','silent') OR has_child IS NULL OR has_child NOT IN (0,1)"))
    check("clip_path is clips/<id>.mp4", one("SELECT count(*) FROM clips WHERE clip_path IS NOT NULL AND clip_path<>'clips/'||id||'.mp4'"))
    check("speech_text is NULL or has text, never on silent clips", one(
        "SELECT count(*) FROM clips WHERE speech_text IS NOT NULL AND (trim(speech_text)='' OR audio_kind='silent')"))
    if "p_video_clip" in tables:
        ex = "FROM clips c JOIN p_video_clip p ON p.clip_id=c.id WHERE p.source='excerpt'"
        check("every clip has its private row and the other way round", one("SELECT count(*) FROM clips WHERE id NOT IN (SELECT clip_id FROM p_video_clip)")
              + one("SELECT count(*) FROM p_video_clip p LEFT JOIN clips c ON c.id=p.clip_id AND c.media_id=p.media_id WHERE c.id IS NULL"))
        check("excerpts last 3 to 8 seconds", one(f"SELECT count(*) {ex} AND (c.end_s-c.start_s<{clips.MIN_S}-0.001 OR c.end_s-c.start_s>{clips.MAX_S}+0.001)"))
        check("excerpts have a score and has_child=1", one(f"SELECT count(*) {ex} AND (c.score IS NULL OR c.has_child<>1)"))
        check("focus lies inside the picture", one("SELECT count(*) FROM p_video_clip WHERE focus_x NOT BETWEEN 0 AND 1 OR focus_y NOT BETWEEN 0 AND 1 "
                                                  "OR (source='excerpt' AND (focus_x IS NULL OR focus_y IS NULL))"))
        check("live clips belong to live stills, excerpts to videos", one(
            "SELECT count(*) FROM p_video_clip p JOIN media m ON m.id=p.media_id WHERE m.kind<>CASE p.source WHEN 'live' THEN 'live' ELSE 'video' END"))
        check("media with two live clips, or an excerpt written twice", one(
            "SELECT count(*) FROM (SELECT 1 FROM p_video_clip WHERE source='live' GROUP BY media_id HAVING count(*)>1)") + one(
            f"SELECT count(*) FROM (SELECT 1 {ex} GROUP BY c.media_id, c.start_s, c.end_s HAVING count(*)>1)"))
        if "p_video_span" in tables:
            check("the child is on screen for the whole excerpt", one(
                f"""SELECT count(*) {ex} AND NOT EXISTS (SELECT 1 FROM p_video_span s WHERE s.media_id=c.media_id
                    AND s.start_s<=c.start_s+0.001 AND s.end_s>=c.end_s-0.001)"""))
    if "p_video_scan" in tables:
        check("spans lie inside a scanned video", one(
            """SELECT count(*) FROM p_video_span s LEFT JOIN p_video_scan v ON v.media_id=s.media_id AND v.status='ok'
               WHERE v.media_id IS NULL OR s.start_s<0 OR s.end_s<=s.start_s OR s.end_s>v.duration_s+v.step_s"""))
    check("clips of banned media or letter-case twins", sum(p in gapfill.case_twins(db) for p, in db.execute(
        "SELECT m.path FROM clips c JOIN media m ON m.id=c.media_id WHERE c.clip_path IS NOT NULL")) + one(
        "SELECT count(*) FROM clips WHERE clip_path IS NOT NULL AND media_id IN (SELECT media_id FROM media_decisions WHERE decision='ban')"))

    rows = db.execute("SELECT clip_path, end_s-start_s FROM clips WHERE clip_path IS NOT NULL").fetchall()
    folder = gfdb.GF_DATA / "clips"
    have = {f"clips/{p.name}" for p in folder.iterdir() if p.name != ".DS_Store"} if folder.is_dir() else set()
    check(f"{len(rows)} clip files exist", sum(p not in have for p, _ in rows))
    check("files in clips/ without a row", len(have - {p for p, _ in rows}))

    def problems(row):
        try:
            return clips.check_file(gfdb.GF_DATA / row[0], row[1])
        except (media.BadMedia, media.NasGone):
            return ["unreadable"]
    with ThreadPoolExecutor(6) as pool:
        bad = [p for p in pool.map(problems, [r for r in rows if r[0] in have]) if p]
    check("files are H.264 + AAC, SDR, 30 fps, upright, at most 1920, right length", len(bad))
    for what, k in Counter(x for p in bad for x in p).most_common():
        print(f"  {k} x {what}")
    pages = {p.name for p in (gfdb.GF_DATA / "sheets").glob("clip-[0-9]*.jpg")}
    listing = gfdb.GF_DATA / "sheets/clip-index.tsv"
    if pages or listing.exists():
        head, *lines = [l.split("\t") for l in listing.read_text().splitlines()]
        ids = {int(l[1]) for l in lines}
        check(f"{len(ids)} excerpts on {len(pages)} sheets: index columns, pages and clips agree", (tuple(head) != clip_sheets.HEAD)
              + sum(len(l) != len(head) for l in lines) + (len(ids) != len(lines)) + len({l[0] for l in lines} ^ pages)
              + len(ids - {e["id"] for e in clip_sheets.excerpts(db)}))
        check("held-back excerpts on a sheet", len(ids & clip_sheets.held(db).keys()))
        check("sheets with metadata", sum(bool(Image.open(gfdb.GF_DATA / "sheets" / p).getexif()) for p in pages))
    if n:
        print("clips by kind of sound:", dict(db.execute("SELECT audio_kind, count(*) FROM clips GROUP BY 1")),
              "| with words:", one("SELECT count(speech_text) FROM clips"), "| cut:", len(rows))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(verify(sqlite3.connect(f"file:{gfdb.GF_DATA}/index.db?mode=ro", uri=True)))
