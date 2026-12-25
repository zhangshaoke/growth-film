"""Shared paths and index.db access for the pipeline scripts."""
import os
import sqlite3
from pathlib import Path
from zoneinfo import ZoneInfo

GF_DATA = Path(os.environ.get("GF_DATA", Path.home() / "Movies/growth-film"))
NAS_ROOT = Path(os.environ.get("NAS_ROOT", Path.home() / "growth-film-originals"))
VIDEO_FOLDER = os.environ.get("GF_VIDEO_FOLDER", "videos")   # below NAS_ROOT: videos kept apart from the photos
ALBUM_FOLDER = os.environ.get("GF_ALBUM_FOLDER", "albums")   # below NAS_ROOT: scanned or retouched pictures
TOP_FOLDERS = ("pictures", VIDEO_FOLDER, ALBUM_FOLDER)
LOCAL_TZ = ZoneInfo(os.environ.get("GF_TZ", "Asia/Shanghai"))
LOCAL_GROUP_BASE = 1_000_000  # face_groups ids from here up belong to the local gap-fill


def connect(path: Path | None = None) -> sqlite3.Connection:
    """Open index.db in WAL mode and create any missing contract table."""
    db = sqlite3.connect(path or GF_DATA / "index.db", isolation_level=None, timeout=30)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA foreign_keys=ON")
    db.executescript((Path(__file__).parent / "schema.sql").read_text())
    db.execute("INSERT OR IGNORE INTO meta VALUES ('schema_version', '1')")
    return db


def recount_groups(db: sqlite3.Connection) -> None:
    """Bring every face_groups counter in line with `faces`, from both sources. One pass over `faces`,
    because this runs inside a write transaction while the review page may be waiting."""
    db.execute("UPDATE face_groups SET face_count=0, media_count=0, first_taken_at=NULL, last_taken_at=NULL "
               "WHERE id NOT IN (SELECT group_id FROM faces WHERE group_id IS NOT NULL)")
    db.execute("""UPDATE face_groups SET face_count=c.n, media_count=c.media, first_taken_at=c.first, last_taken_at=c.last
        FROM (SELECT f.group_id g, count(*) n, count(DISTINCT f.media_id) media, min(m.taken_at) first, max(m.taken_at) last
              FROM faces f JOIN media m ON m.id=f.media_id GROUP BY f.group_id) c WHERE c.g=face_groups.id""")
    db.execute("""UPDATE face_groups SET cover_face_id = c.lowest
        FROM (SELECT g.id, (SELECT group_id FROM faces WHERE id=g.cover_face_id) IS g.id AS good, x.lowest FROM face_groups g
              LEFT JOIN (SELECT group_id, min(id) lowest FROM faces GROUP BY group_id) x ON x.group_id=g.id) c
        WHERE c.id=face_groups.id AND NOT c.good""")
