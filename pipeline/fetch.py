"""Bring the files the shortlist needs from the NAS to this Mac.

  fetch.py plan    write the list into p_fetch and print its size (works without the NAS)
  fetch.py run     fetch it: stills become proxies, Live motion files are copied to $GF_DATA/motion/

`run --first N` handles only the first N stills and N motion files, as a trial. `run` skips what is already here, so it can be stopped and started again at any point.
"""
import shutil
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

import facelib
import gfdb
import score
from gapfill import case_twins

READ_MBPS = 22  # both jobs together, a typical SMB rate; only used for the estimate
PRIVATE = """CREATE TABLE IF NOT EXISTS p_fetch (  -- files still missing on this Mac when the plan was made
  path TEXT PRIMARY KEY, media_id INTEGER NOT NULL, what TEXT NOT NULL CHECK (what IN ('still','motion')),
  bytes INTEGER, dest TEXT NOT NULL)"""


def plan(db) -> list[tuple]:
    """Shortlisted and face-lapse stills without a proxy, and the motion part of every shortlisted live still."""
    unsafe = case_twins(db)
    rows, skipped = [], Counter()
    for mid, path, live, size, has_proxy, listed, motion_bytes in db.execute(
            """SELECT m.id, m.path, m.live_video_path, m.bytes, m.proxy_path IS NOT NULL, m.id IN (SELECT media_id FROM p_shortlist), v.bytes
               FROM media m LEFT JOIN p_motion v ON v.path=m.live_video_path
               WHERE m.id IN (SELECT media_id FROM p_shortlist UNION SELECT media_id FROM p_lapse) ORDER BY m.path"""):
        wanted = [] if has_proxy else [(path, mid, "still", size, f"proxies/{mid}.jpg")]
        if live and listed:
            wanted.append((live, mid, "motion", motion_bytes, f"motion/{mid}.mov"))
        for r in wanted:
            if r[0] in unsafe:
                skipped[f"{r[2]}: letter-case twin"] += 1
            elif not (gfdb.GF_DATA / r[4]).is_file() or r[2] == "still":
                rows.append(r)
    score.replace_rows(db, "p_fetch", rows)
    for what in ("still", "motion"):
        sizes = [r[3] for r in rows if r[2] == what]
        gb = sum(s or 0 for s in sizes) / 1e9
        print(f"{what}: {len(sizes)} files, {gb:.1f} GB, about {gb * 1000 / READ_MBPS / 60:.0f} min at {READ_MBPS} MB/s"
              + (f", {sizes.count(None)} of unknown size" if None in sizes else ""))
    print(f"skipped: {dict(skipped)}")
    return rows


def nas_ok() -> bool:
    try:
        return any((gfdb.NAS_ROOT / "pictures").iterdir())
    except OSError:
        return False


def fetch_one(row) -> str:
    path, mid, what, _, dest = row
    out = gfdb.GF_DATA / dest
    if out.is_file():
        return "already here"
    part = out.with_name(f".{mid}.part")
    try:
        source = gfdb.NAS_ROOT / path
        if what == "still":
            facelib.load_upright(source.read_bytes()).save(part, "JPEG", quality=92, subsampling=0)
        else:
            shutil.copyfile(source, part)
            if part.stat().st_size != source.stat().st_size:
                return "failed: short copy"
        part.rename(out)  # only complete files get the final name
        return "fetched"
    except (OSError, ValueError, SyntaxError) as e:
        return f"failed: {type(e).__name__}"
    finally:
        part.unlink(missing_ok=True)


def run(db, first: int | None = None) -> int:
    rows = db.execute("SELECT path, media_id, what, bytes, dest FROM p_fetch ORDER BY what DESC, path").fetchall()  # stills first
    if first is not None:
        rows = [r for what in ("still", "motion") for r in [r for r in rows if r[2] == what][:first]]
    need = sum(r[3] or 0 for r in rows if not (gfdb.GF_DATA / r[4]).is_file())
    if not nas_ok():
        print("NAS_ROOT is not mounted; nothing fetched")
        return 2
    if shutil.disk_usage(gfdb.GF_DATA).free < need + 20e9:
        print("less than 20 GB would stay free; nothing fetched")
        return 3
    for d in ("proxies", "motion"):
        (gfdb.GF_DATA / d).mkdir(exist_ok=True)
    start, stats = time.time(), Counter()
    with ThreadPoolExecutor(8) as pool:
        for i in range(0, len(rows), 32):
            if not nas_ok():
                print(f"NAS_ROOT went away after {sum(stats.values())} of {len(rows)}: {dict(stats)}. Run again when it is back.")
                return 2
            batch = rows[i:i + 32]
            res = list(pool.map(fetch_one, batch))
            stats.update(res)
            db.execute("BEGIN IMMEDIATE")
            db.executemany("UPDATE media SET proxy_path=? WHERE id=?",
                           [(r[4], r[1]) for r, s in zip(batch, res) if r[2] == "still" and not s.startswith("failed")])
            db.execute("COMMIT")
            if i % 320 == 0:
                print(f"{i + len(batch)} of {len(rows)}, {time.time() - start:.0f}s", flush=True)
    print(f"done: {dict(stats)}, {time.time() - start:.0f}s")
    return 1 if any(s.startswith("failed") for s in stats) else 0


def main() -> int:
    db = score.open_db()
    db.execute(PRIVATE)
    step = sys.argv[1] if len(sys.argv) > 1 else ""
    if step == "plan":
        plan(db)
        return 0
    if step == "run":
        return run(db, int(sys.argv[sys.argv.index("--first") + 1]) if "--first" in sys.argv else None)
    raise SystemExit(__doc__)


if __name__ == "__main__":
    sys.exit(main())
