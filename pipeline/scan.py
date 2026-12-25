"""Index every media file under NAS_ROOT into index.db `media`.

Reads directory listings, sizes and mtimes only; never opens a media file.
"""
import os
import re
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import gfdb
from bulkdir import FILE, FOLDER, list_folder

PHOTO_EXT = {".jpg", ".jpeg", ".png", ".heic", ".heif", ".gif"}
VIDEO_EXT = {".mov", ".mp4", ".m4v", ".avi", ".3gp", ".mts"}
# Stills that can carry a Live Photo motion part. When a HEIC and a JPG twin share one .mov, the JPG
# gets it: the twins are the same shot, and QuMagie found faces and tags only on the JPG.
LIVE_STILL_EXT = (".jpg", ".jpeg", ".heic", ".heif")
SKIP_DIRS = {"@Recycle", "@Recently-Snapshot", ".@__thumb", ".streams"}
SKIP_DIRS |= set(filter(None, os.environ.get("GF_SKIP_DIRS", "").split(":")))  # more folder names to leave out

NAME_PATTERNS = (
    (re.compile(r"^(\d{4})-(\d\d)-(\d\d) (\d\d)\.(\d\d)\.(\d\d)(?!\d)"), "ymd"),
    (re.compile(r"^ScreenRecording_(\d\d)-(\d\d)-(\d{4}) (\d\d)-(\d\d)-(\d\d)(?!\d)"), "mdy"),
    (re.compile(r"(?<!\d)(20\d\d)(\d\d)(\d\d)[_-]?(\d\d)(\d\d)(\d\d)(?!\d)"), "ymd"),
)


def taken_from_name(name: str) -> str | None:
    for pattern, order in NAME_PATTERNS:
        m = pattern.search(name)
        if not m:
            continue
        a, b, c, *hms = map(int, m.groups())
        y, mo, d = (a, b, c) if order == "ymd" else (c, a, b)
        try:
            return datetime(y, mo, d, *hms).isoformat()
        except ValueError:
            continue
    return None


def list_dir(root: Path, rel: str) -> tuple[list[str], list[tuple[str, int, int]]]:
    """Return (subfolders, [(path, bytes, mtime)]) of one folder, paths relative to root."""
    dirs, files = [], []
    for e in list_folder(root / rel):
        if e.name.startswith((".", "@")) or e.name in SKIP_DIRS:
            continue
        if e.type == FOLDER:
            dirs.append(f"{rel}/{e.name}")
        elif e.type == FILE:
            files.append((f"{rel}/{e.name}", e.size, e.mtime))
    return dirs, files


def walk(root: Path, tops=gfdb.TOP_FOLDERS, workers: int = 4) -> list[tuple[str, int, int]]:
    """List all files below the top folders. Any listing error aborts: a partial scan would
    look like deleted files."""
    files, level = [], list(tops)
    with ThreadPoolExecutor(workers) as pool:
        while level:
            results = list(pool.map(lambda rel: list_dir(root, rel), level))
            level = [d for dirs, _ in results for d in dirs]
            files += [f for _, fs in results for f in fs]
    return sorted(files)


def build_rows(files) -> tuple[list[dict], Counter]:
    """Pair Live Photos and return one row per media item."""
    stats = Counter()
    stills: dict[str, dict[str, str]] = {}
    for path, _, _ in files:
        stem, ext = os.path.splitext(path)
        if ext.lower() in LIVE_STILL_EXT:
            stills.setdefault(stem.casefold(), {}).setdefault(ext.lower(), path)

    motion: dict[str, str] = {}  # still path -> .mov path
    paired_movs = set()
    for path, _, _ in files:
        stem, ext = os.path.splitext(path)
        if ext.lower() != ".mov":
            continue
        candidates = stills.get(stem.casefold(), {})
        still = next((candidates[e] for e in LIVE_STILL_EXT if e in candidates), None)
        if still and still not in motion:
            motion[still] = path
            paired_movs.add(path)

    rows = []
    for path, size, mtime in files:
        ext = os.path.splitext(path)[1].lower()
        if ext in PHOTO_EXT:
            kind = "live" if path in motion else "photo"
        elif ext in VIDEO_EXT:
            if path in paired_movs:
                stats["paired .mov"] += 1
                continue
            kind = "video"
        else:
            stats[f"ignored {ext or '(no extension)'}"] += 1
            continue
        taken, src = taken_from_name(path.rsplit("/", 1)[1]), "filename"
        if taken is None:
            local = datetime.fromtimestamp(mtime, gfdb.LOCAL_TZ)
            taken, src = local.replace(tzinfo=None).isoformat(), "mtime"
        rows.append(dict(path=path, kind=kind, live=motion.get(path), taken=taken, src=src, bytes=size))
    return rows, stats


UPSERT = """
INSERT INTO media (path, kind, live_video_path, taken_at, taken_src, bytes)
VALUES (:path, :kind, :live, :taken, :src, :bytes)
ON CONFLICT(path) DO UPDATE SET
  kind = excluded.kind, live_video_path = excluded.live_video_path, bytes = excluded.bytes,
  -- mtime is the weakest source: keep a better time an earlier export already found
  taken_at = CASE WHEN excluded.taken_src = 'mtime' THEN media.taken_at ELSE excluded.taken_at END,
  taken_src = CASE WHEN excluded.taken_src = 'mtime' THEN media.taken_src ELSE excluded.taken_src END
"""


def store(db, rows, allow_shrink: bool = False) -> Counter:
    """Upsert rows and drop media that left the disk, except rows the owner decided on."""
    stats = Counter()
    before = db.execute("SELECT count(*) FROM media").fetchone()[0]
    if not rows or (len(rows) < before * 0.9 and not allow_shrink):
        raise SystemExit(f"refusing: scan found {len(rows)} media, index has {before}. "
                         "Is the NAS mounted? Pass --allow-shrink if this is real.")
    db.execute("BEGIN IMMEDIATE")
    try:
        db.executemany(UPSERT, rows)
        db.execute("CREATE TEMP TABLE seen (path TEXT PRIMARY KEY)")
        db.executemany("INSERT INTO seen VALUES (?)", [(r["path"],) for r in rows])
        gone = "SELECT id FROM media WHERE path NOT IN (SELECT path FROM seen)"
        stats["missing but kept (owner decision)"] = db.execute(
            f"SELECT count(DISTINCT media_id) FROM media_decisions WHERE media_id IN ({gone})").fetchone()[0]
        db.execute(f"CREATE TEMP TABLE stale AS {gone} AND id NOT IN (SELECT media_id FROM media_decisions)")
        db.execute("DELETE FROM candidates WHERE media_id IN (SELECT id FROM stale) OR clip_id IN "
                   "(SELECT id FROM clips WHERE media_id IN (SELECT id FROM stale))")
        for table in ("faces", "tags", "scores", "clips"):
            db.execute(f"DELETE FROM {table} WHERE media_id IN (SELECT id FROM stale)")
        stats["removed"] = db.execute("DELETE FROM media WHERE id IN (SELECT id FROM stale)").rowcount
        db.execute("DROP TABLE seen")
        db.execute("DROP TABLE stale")
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        raise
    stats["before"] = before
    stats["after"] = db.execute("SELECT count(*) FROM media").fetchone()[0]
    return stats


def main() -> None:
    files = walk(gfdb.NAS_ROOT)
    rows, stats = build_rows(files)
    stats += store(gfdb.connect(), rows, "--allow-shrink" in sys.argv[1:])
    print(f"files listed: {len(files)}")
    for key, n in sorted((stats + Counter(
            f"{r['path'].split('/')[0]} {r['kind']}" for r in rows) + Counter(
            f"taken_src {r['src']}" for r in rows)).items()):
        print(f"{key}: {n}")


if __name__ == "__main__":
    main()
