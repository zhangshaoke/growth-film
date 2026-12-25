"""Fill index.db from the working QuMagie database. Run scan.py first and
`qumagie_db.sh start` before this. See QUMAGIE_SCHEMA.md for the source tables.
"""
import json
import os
import subprocess
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

import gfdb

PREFIX = "Multimedia/"  # QuMagie's name for NAS_ROOT
RAW_DIM_EXT = (".heic", ".heif")

PICTURES = """SELECT JSON_ARRAY(p.iPictureId, CONCAT(d.cFullPath, p.cFileName), p.iWidth, p.iHeight,
  p.Orientation, p.dateTime, p.FacialFlag) FROM pictureTable p JOIN dirTable d USING (iDirId)"""
VIDEOS = """SELECT JSON_ARRAY(v.iVideoId, CONCAT(d.cFullPath, v.cFileName), v.iWidth, v.iHeight,
  v.Duration, v.dateTime, v.iFileSize) FROM videoTable v JOIN dirTable d USING (iDirId)"""
FACES = "SELECT JSON_ARRAY(FaceId, MediaType, MediaId, X, Y, Width, Height, ClusterId) FROM mediaFaceTable"
CLUSTERS = "SELECT JSON_ARRAY(ClusterId, KeyFaceId) FROM faceClusterTable"
TAGS = """SELECT JSON_ARRAY(m.iPictureId, c.Description_zh_CN, m.Score) FROM pictureImgClassMapping m
  JOIN pictureImgClass c ON c.ImgClassId = m.ImgClass"""
SIMILAR = "SELECT JSON_ARRAY(GroupId, iPictureId) FROM pictureGroupMapping"
# Tables that were empty in the library this was written for. If one ever has rows, the export would silently lose data.
EXPECT_EMPTY = ("faceGroupTable", "faceGroupClusterMapping", "pictureFaceNameTable",
                "placeAddress", "placeAddressRegionMapping", "placeRegion")


def query(sql: str) -> list:
    out = subprocess.run([str(Path(__file__).with_name("qumagie_db.sh")), "sql"], input=sql + ";",
                         text=True, capture_output=True, check=True).stdout
    return [json.loads(line) for line in out.splitlines()]


def display_size(path: str, w, h, orientation) -> tuple[int | None, int | None]:
    """QuMagie stores JPEG sizes as displayed but HEIC sizes as stored on the sensor."""
    if not w or not h:
        return None, None
    if path.lower().endswith(RAW_DIM_EXT) and orientation in (5, 6, 7, 8) and w > h:
        return h, w
    return w, h


def wall_time(epoch: int | None) -> str | None:
    """QuMagie's dateTime is local wall-clock time encoded as if it were UTC."""
    if not epoch or epoch <= 0:
        return None
    return datetime.fromtimestamp(epoch, timezone.utc).replace(tzinfo=None).isoformat()


def find_twins(paths: dict[int, str]) -> list[tuple[int, int]]:
    """(HEIC id, JPG id) for stills with the same folder and base name: one shot in two formats."""
    by_stem = defaultdict(dict)
    for mid, path in sorted(paths.items(), reverse=True):  # lowest id wins when a name occurs twice
        stem, ext = os.path.splitext(path)
        by_stem[stem.casefold()]["heic" if ext.lower() in RAW_DIM_EXT else "jpg" if ext.lower() in (".jpg", ".jpeg") else "x"] = mid
    return sorted((v["heic"], v["jpg"]) for v in by_stem.values() if "heic" in v and "jpg" in v)


def merge_groups(pairs, keep) -> dict[int, int]:
    """member id -> group id. A picture can sit in two overlapping groups, so overlapping groups
    are merged; the id is the smallest group id in the set. Groups left with one member vanish."""
    parent: dict[int, int] = {}

    def find(g):
        parent.setdefault(g, g)
        while parent[g] != g:
            parent[g] = parent[parent[g]]
            g = parent[g]
        return g

    first: dict[int, int] = {}
    for group, pic in pairs:
        if pic not in keep:
            continue
        a, b = find(group), find(first.setdefault(pic, group))
        parent[max(a, b)] = min(a, b)
    members = defaultdict(list)
    for pic, group in first.items():
        members[find(group)].append(pic)
    return {pic: g for g, pics in members.items() if len(pics) > 1 for pic in pics}


def export(db, src: dict, thumbs: set[int]) -> Counter:
    stats = Counter()
    by_path = {}
    for mid, path, kind, live in db.execute("SELECT id, path, kind, live_video_path FROM media"):
        by_path[path] = (mid, kind)
        if live:
            by_path[live] = (mid, "motion")

    def locate(path, want):
        rel = path.removeprefix(PREFIX)
        hit = by_path.get(rel)
        if hit is None:
            top = rel.split("/")[0]
            stats[f"QuMagie {want} without media row, {'indexed folder' if top in gfdb.TOP_FOLDERS else 'skipped folder'}"] += 1
        return hit

    scanned = set()  # media ids QuMagie ran its face scan on
    known = {p[0] for p in src["pictures"]}

    def dropped(what, pid):
        reason = "file missing" if pid in known else "orphan of a deleted QuMagie picture"
        stats[f"{what} dropped, {reason}"] += 1

    media_updates, taken, durations, motion, pics = [], [], [], [], {}
    for pid, path, w, h, orient, when, scan_flag in src["pictures"]:
        hit = locate(path, "picture")
        if hit:
            dw, dh = display_size(path, w, h, orient)
            pics[pid] = (hit[0], w, h)
            if scan_flag == 1:
                scanned.add(hit[0])
            media_updates.append((pid, dw, dh, hit[0]))
            taken.append((wall_time(when), hit[0]))
    for vid, path, w, h, dur, when, size in src["videos"]:
        hit = locate(path, "video")
        if not hit:
            continue
        durations.append((dur or None, hit[0]))
        if hit[1] == "video":
            media_updates.append((vid, w or None, h or None, hit[0]))
            taken.append((wall_time(when), hit[0]))
        else:
            stats["QuMagie video is a Live motion part"] += 1
            motion.append((path.removeprefix(PREFIX), size))

    faces = []
    for fid, mtype, pid, x, y, w, h, cluster in src["faces"]:
        if mtype != 1:
            raise SystemExit(f"unexpected face MediaType {mtype}; only pictures are mapped")
        if pid not in pics:
            dropped("faces", pid)
            continue
        mid, iw, ih = pics[pid]
        box = (x / iw, y / ih, w / iw, h / ih) if None not in (x, y, w, h) and iw and ih else (None,) * 4
        thumb = f"qumagie/facedata/FaceThumb_{fid}.jpg" if fid in thumbs else None
        stats["faces without thumbnail"] += thumb is None
        faces.append((fid, mid, cluster or None, *box, thumb))

    tags = {}
    for pid, tag, score in src["tags"]:
        if pid not in pics:
            dropped("tags", pid)
            continue
        key = (pics[pid][0], tag)
        stats["tags merged, same label"] += key in tags
        tags[key] = max(tags.get(key, 0), score / 10000)

    twins = find_twins(dict(db.execute("SELECT id, path FROM media WHERE kind<>'video'")))
    pairs = [(g, pics[p][0]) for g, p in src["similar"] if p in pics]
    # A twin pair is a group of its own, merged into the JPG's similar group when there is one.
    pairs += [(gfdb.LOCAL_GROUP_BASE + jpg, m) for heic, jpg in twins for m in (heic, jpg)]
    dup = merge_groups(pairs, {m for _, m in pairs})
    twin_scanned = {heic for heic, jpg in twins if jpg in scanned}
    covered = scanned | twin_scanned
    unscanned = [(m,) for m, in db.execute("SELECT id FROM media WHERE kind<>'video'") if m not in covered]
    stats["HEIC/JPG twin pairs"] = len(twins)

    db.execute("BEGIN IMMEDIATE")
    try:
        db.execute("UPDATE media SET qumagie_id=NULL, dup_group=NULL")
        db.executemany("UPDATE media SET qumagie_id=?, width=?, height=? WHERE id=?", media_updates)
        db.execute("UPDATE media SET duration_s=NULL WHERE kind='photo'")
        db.executemany("UPDATE media SET duration_s=? WHERE id=?", durations)
        db.executemany("UPDATE media SET taken_at=?1, taken_src='qumagie' "
                       "WHERE id=?2 AND taken_src IN ('mtime','qumagie') AND ?1 IS NOT NULL", taken)
        db.executemany("UPDATE media SET dup_group=? WHERE id=?", [(g, m) for m, g in dup.items()])
        # Sizes of the Live motion files, so fetch.py can plan without the NAS.
        db.execute("CREATE TABLE IF NOT EXISTS p_motion (path TEXT PRIMARY KEY, bytes INTEGER)")
        db.execute("DELETE FROM p_motion")
        db.executemany("INSERT INTO p_motion VALUES (?,?)", motion)
        # Work list for gapfill.py: stills without a face scan of their own or of their twin.
        db.execute("CREATE TABLE IF NOT EXISTS p_unscanned (media_id INTEGER PRIMARY KEY)")
        db.execute("DELETE FROM p_unscanned")
        db.executemany("INSERT INTO p_unscanned VALUES (?)", unscanned)

        db.execute("DELETE FROM tags WHERE source='qumagie'")
        db.executemany("INSERT INTO tags VALUES (?,?,?,'qumagie')", [(m, t, s) for (m, t), s in tags.items()])

        db.execute("DELETE FROM faces WHERE source='qumagie'")
        db.executemany("INSERT INTO face_groups (id, face_count, media_count, cover_face_id) VALUES (?,0,0,?) "
                       "ON CONFLICT(id) DO UPDATE SET cover_face_id=excluded.cover_face_id", src["clusters"])
        db.executemany("INSERT INTO faces (id, media_id, group_id, x, y, w, h, thumb_path, source) "
                       "VALUES (?,?,?,?,?,?,?,?,'qumagie')", faces)
        gfdb.recount_groups(db)
        stats["groups dropped, no face left"] = db.execute(
            "DELETE FROM face_groups WHERE face_count=0 AND id<? AND id NOT IN (SELECT group_id FROM group_decisions)",
            (gfdb.LOCAL_GROUP_BASE,)).rowcount
        now = datetime.now(gfdb.LOCAL_TZ).isoformat(timespec="seconds")
        db.executemany("INSERT INTO meta VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                       [("exported_at", now), ("qumagie_face_count", str(len(src["faces"])))])
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        raise
    stats["faces written"] = len(faces)
    stats["tags written"] = len(tags)
    return stats


def main() -> None:
    for table in EXPECT_EMPTY:
        if query(f"SELECT count(*) FROM {table}")[0]:
            raise SystemExit(f"{table} is not empty; this export does not map it yet")
    src = {k: query(q) for k, q in dict(pictures=PICTURES, videos=VIDEOS, faces=FACES, clusters=CLUSTERS,
                                        tags=TAGS, similar=SIMILAR).items()}
    thumbs = {int(p.stem.split("_")[1]) for p in (gfdb.GF_DATA / "qumagie/facedata").glob("FaceThumb_*.jpg")}
    for key, rows in src.items():
        print(f"QuMagie {key}: {len(rows)}")
    print(f"thumbnails on disk: {len(thumbs)}, without a face row: "
          f"{len(thumbs - {f[0] for f in src['faces']})}")
    for key, n in sorted(export(gfdb.connect(), src, thumbs).items()):
        print(f"{key}: {n}")


if __name__ == "__main__":
    main()
