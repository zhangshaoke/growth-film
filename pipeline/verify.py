"""Check index.db against the disk and print the aggregate tables used in the pipeline report.

Exit code 1 when a check fails. Prints counts, group ids and group names only.
"""
import sqlite3
import sys

from PIL import Image

import gfdb
import scan
from qumagie_export import find_twins
from score import held_back


def table(head, rows):
    print("\n| " + " | ".join(head) + " |\n|" + "---|" * len(head))
    for r in rows:
        print("| " + " | ".join("" if v is None else str(v) for v in r) + " |")


def verify_shortlist(db, sql, one, check):
    """Rules of score.py and fetch.py, recomputed here with plain SQL."""
    s = "p_shortlist s JOIN media m ON m.id=s.media_id"
    starred = "m.id IN (SELECT media_id FROM media_decisions WHERE decision='star')"
    check(f"{one('SELECT count(*) FROM p_shortlist')} shortlisted: none banned, none before the birthday", one(
        f"""SELECT count(*) FROM {s} WHERE m.id IN (SELECT media_id FROM media_decisions WHERE decision='ban')
            OR substr(m.taken_at,1,10) < (SELECT value FROM meta WHERE key='child_birthday')"""))
    check("shortlist: a dup_group used twice", one(f"SELECT count(*) FROM (SELECT 1 FROM {s} WHERE dup_group IS NOT NULL AND NOT {starred} GROUP BY dup_group HAVING count(*)>1)"))
    check("shortlist: days over 6 or minutes over 2, stars aside", sum(one(
        f"SELECT count(*) FROM (SELECT 1 FROM {s} WHERE NOT {starred} GROUP BY s.age_month, substr(m.taken_at,1,{n}) HAVING count(*)>{cap})")
        for n, cap in ((10, 6), (16, 2))))
    check("shortlist: months over 40", one(
        """SELECT count(*) FROM (SELECT age_month FROM p_shortlist GROUP BY 1 HAVING count(*)>40)"""))
    check("face-lapse picks marked ready without eyes", one("SELECT count(*) FROM p_lapse WHERE status='ready' AND eyes IS NULL"))
    check("shortlisted or face-lapse stills with neither a proxy nor a fetch entry, letter-case twins aside", one(
        """SELECT count(*) FROM media WHERE id IN (SELECT media_id FROM p_shortlist UNION SELECT media_id FROM p_lapse) AND proxy_path IS NULL
           AND path NOT IN (SELECT path FROM p_fetch) AND lower(path) NOT IN (SELECT lower(path) FROM media GROUP BY 1 HAVING count(*)>1)"""))
    held = held_back(db)
    for what, where in (("candidate stills", "candidates WHERE clip_id IS NULL"), ("stills on a sheet", "candidates WHERE clip_id IS NULL AND sheet IS NOT NULL"),
                        ("face-lapse picks", "p_lapse")):
        check(f"{what} that are held back", sum(m in held for m, in sql(f"SELECT media_id FROM {where}")))
    laid = {s for s, in sql("SELECT DISTINCT sheet FROM candidates WHERE sheet IS NOT NULL")}
    check("sheet files that candidates does not list, or the reverse", len(laid ^ {p.name for p in (gfdb.GF_DATA / "sheets").glob("sheet-*.jpg")}))
    if one("SELECT count(*) FROM sqlite_master WHERE name='p_event_pick'"):
        picks = "p_event_pick WHERE sheet IS NOT NULL"
        check(f"{one(f'SELECT count(*) FROM {picks}')} stills on event sheets: held back", sum(m in held for m, in sql(f"SELECT media_id FROM {picks}")))
        check("event sheet stills that are candidates too", one(f"SELECT count(*) FROM {picks} AND media_id IN (SELECT media_id FROM candidates)"))
        check("event sheet files that p_event_pick does not list, or the reverse", len(
            {s for s, in sql(f"SELECT DISTINCT sheet FROM {picks}")} ^ {p.name for p in (gfdb.GF_DATA / "sheets").glob("event-*.jpg")}))
    family = "p.company GLOB '*mom*' OR p.company GLOB '*dad*' OR p.company GLOB '*grandparent*'"
    table(["age month", "pool", "pool live", "pool with family", "shortlisted", "live", "with family", "stills to fetch", "face-lapse picks"], sql(
        f"""SELECT p.age_month, count(*), sum(m.kind='live'), sum({family}), sum(s.media_id IS NOT NULL), sum(s.media_id IS NOT NULL AND m.kind='live'),
              sum(s.media_id IS NOT NULL AND ({family})), sum(m.path IN (SELECT path FROM p_fetch)), sum(l.media_id IS NOT NULL)
            FROM p_pool p JOIN media m ON m.id=p.media_id LEFT JOIN p_shortlist s ON s.media_id=p.media_id
            LEFT JOIN p_lapse l ON l.media_id=p.media_id GROUP BY 1"""))


def main() -> int:
    db = sqlite3.connect(f"file:{gfdb.GF_DATA}/index.db?mode=ro", uri=True)
    sql = lambda q, *a: db.execute(q, a).fetchall()
    one = lambda q, *a: sql(q, *a)[0][0]
    failed = 0

    def check(name, bad):
        nonlocal failed
        failed += bool(bad)
        print(f"{'FAIL' if bad else 'PASS'}: {name} ({bad} bad)")

    if (gfdb.NAS_ROOT / "pictures").is_dir():
        listed = {p for p, _, _ in scan.walk(gfdb.NAS_ROOT)}
        paths = [p for p, in sql("SELECT path FROM media UNION ALL "
                                 "SELECT live_video_path FROM media WHERE live_video_path IS NOT NULL")]
        check(f"{len(paths)} media and motion paths exist under NAS_ROOT", sum(p not in listed for p in paths))
    else:
        print("SKIP: paths under NAS_ROOT, the share is not mounted")
    thumbs = [t for t, in sql("SELECT thumb_path FROM faces WHERE thumb_path IS NOT NULL")]
    have = {f"{d}/{p.name}" for d in ("qumagie/facedata", "local-faces") if (gfdb.GF_DATA / d).is_dir()
            for p in (gfdb.GF_DATA / d).iterdir()}
    check(f"{len(thumbs)} thumb_path files exist", sum(t not in have for t in thumbs))
    check("foreign keys", len(sql("PRAGMA foreign_key_check")))
    check("face boxes inside the image", one("SELECT count(*) FROM faces WHERE x<0 OR y<0 OR w<=0 OR h<=0 "
                                             "OR x+w>1.0001 OR y+h>1.0001"))
    check("group counts equal a recount from faces", one(
        """SELECT count(*) FROM face_groups g WHERE face_count<>(SELECT count(*) FROM faces WHERE group_id=g.id)
           OR media_count<>(SELECT count(DISTINCT media_id) FROM faces WHERE group_id=g.id)"""))

    local = {t for t, in sql("SELECT thumb_path FROM faces WHERE source='local'")}
    check(f"{len(local)} local faces: id from 1000000, box, own crop", one(
        """SELECT count(*) FROM faces WHERE source='local' AND (id<1000000 OR x IS NULL OR y IS NULL OR w IS NULL OR h IS NULL
           OR thumb_path IS NOT 'local-faces/' || id || '.jpg')""") + one("SELECT count(*) FROM faces WHERE source='qumagie' AND id>=1000000"))
    check("crops without a face row", len({h for h in have if h.startswith("local-faces/")} - local))
    check("stills detected twice", one("SELECT count(*) FROM (SELECT 1 FROM faces WHERE source='local' GROUP BY media_id, x, y, w, h HAVING count(*)>1)"))
    gap = sql("SELECT proxy_path, max(width, height) FROM media WHERE id IN (SELECT media_id FROM p_unscanned)")
    edges = [(max(Image.open(gfdb.GF_DATA / p).size), native) for p, native in gap if p and (gfdb.GF_DATA / p).is_file()]
    check(f"{len(gap)} gap stills have a proxy on disk", len(gap) - len(edges))
    check(f"proxy long edge is 2048 or native ({sum(e < 2048 for e, _ in edges)} smaller, "
          f"{sum(e < 2048 and not n for e, n in edges)} of them with unknown native size)",
          sum(e != 2048 and n is not None and e != n or e > 2048 for e, n in edges))
    dup = dict(sql("SELECT id, dup_group FROM media"))
    twins = find_twins(dict(sql("SELECT id, path FROM media WHERE kind<>'video'")))
    check(f"{len(twins)} HEIC/JPG twin pairs share a dup_group", sum(dup[a] is None or dup[a] != dup[b] for a, b in twins))

    if one("SELECT count(*) FROM sqlite_master WHERE name='p_shortlist'"):
        verify_shortlist(db, sql, one, check)

    top = "substr(path,1,instr(path,'/')-1)"
    table(["folder", "kind", "rows"], sql(f"SELECT {top}, kind, count(*) FROM media GROUP BY 1,2"))
    table(["taken_src", "rows"], sql("SELECT taken_src, count(*) FROM media GROUP BY 1"))
    table(["table", "rows"], [(t, one(f"SELECT count(*) FROM {t}")) for t in (
        "media", "faces", "face_groups", "tags", "scores", "clips", "candidates",
        "group_decisions", "media_decisions")])
    table(["media with", "rows"], [
        ("a face", one("SELECT count(DISTINCT media_id) FROM faces")),
        ("tags", one("SELECT count(DISTINCT media_id) FROM tags")),
        ("a place", one("SELECT count(place) FROM media")),
        ("a dup_group", one("SELECT count(dup_group) FROM media")),
        ("no QuMagie row", one("SELECT count(*) FROM media WHERE qumagie_id IS NULL"))])
    table(["never indexed: folder", "month", "photos", "live", "videos"], sql(
        f"""SELECT {top}, substr(taken_at,1,7), sum(kind='photo'), sum(kind='live'), sum(kind='video')
            FROM media WHERE qumagie_id IS NULL GROUP BY 1,2"""))
    big = [i for i, in sql("SELECT group_id FROM faces WHERE source='qumagie' GROUP BY 1 ORDER BY count(DISTINCT media_id) DESC, 1 LIMIT 10")]
    in_big = ", ".join(f"sum(f.group_id={g})" for g in big)
    faces = {r[0]: r[1:] for r in sql(f"""SELECT substr(m.taken_at,1,7), {in_big}, sum(f.group_id>=1000000), sum(f.group_id IS NULL), count(*)
        FROM faces f JOIN media m ON m.id=f.media_id WHERE f.source='local' GROUP BY 1""")}
    withf = lambda extra: f"count(DISTINCT CASE WHEN m.id IN (SELECT media_id FROM faces f WHERE {extra}) THEN m.id END)"
    child = "f.group_id IN (SELECT group_id FROM group_decisions WHERE role='child')"
    months = sql(f"""SELECT substr(m.taken_at,1,7), count(*), {withf("f.source='qumagie'")}, {withf("1")},
        {withf(child + " AND f.source='qumagie'")}, {withf(child)} FROM media m WHERE m.kind<>'video' GROUP BY 1""")
    total = lambda rows: ("total", *(sum(r[i] for r in rows) for i in range(1, len(rows[0]))))
    table(["month", "stills", "with a face, before", "with a face, after", "with a child group, before", "with a child group, after"],
          months + [total(months)])
    rows = [(m[0], *faces.get(m[0], (0,) * (len(big) + 3))) for m in months]
    table(["new local faces", *map(str, big), "local groups", "no group", "all"], rows + [total(rows)])
    table(["local group", "faces", "media", "first", "last"], sql(
        """SELECT id, face_count, media_count, substr(first_taken_at,1,7), substr(last_taken_at,1,7) FROM face_groups
           WHERE id>=1000000 ORDER BY media_count DESC, id"""))
    order = "ORDER BY media_count DESC, id LIMIT ?"
    table(["#", "id", "name", "face_count", "media_count", "first", "last"], [
        (i, *r) for i, r in enumerate(sql(f"""SELECT id, coalesce(name,'(none)'), face_count, media_count,
            substr(first_taken_at,1,7), substr(last_taken_at,1,7) FROM face_groups {order}""", 30), 1)])
    ids = [i for i, in sql(f"SELECT id FROM face_groups {order}", 10)]
    counts = {(g, y): n for g, y, n in sql(
        """SELECT f.group_id, substr(m.taken_at,1,4), count(DISTINCT m.id)
           FROM faces f JOIN media m ON m.id=f.media_id GROUP BY 1,2""")}
    years = sorted({y for g, y in counts if g in ids})
    table(["id", *years], [(g, *(counts.get((g, y), 0) for y in years)) for g in ids])
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
