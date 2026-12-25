"""Find where the child is on screen in the planned videos, and what the sound is there.

  video_scan.py [--budget SECONDS] [--max-priority N] [--ids FILE] [--retry]

Works through p_video_plan in scan_rank order and writes one p_video_scan row per finished video, with its spans,
in one transaction. Stopping it at any point loses only the videos in progress; the next run goes on from there.
--ids takes media ids from a file instead of the plan; --retry also tries videos again that failed before.
Exit codes: 0 done or budget used, 3 the NAS went away.
"""
import argparse
import fcntl
import os
import shutil
import sqlite3
import sys
import time
from collections import Counter
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass
from pathlib import Path

os.environ.setdefault("OPENCV_LOG_LEVEL", "ERROR")

import numpy as np

import facelib
import gapfill
import gfdb
import video_media as media
import video_sound as sound

SCHEMA = """
CREATE TABLE IF NOT EXISTS p_video_scan (
  media_id INTEGER PRIMARY KEY, status TEXT NOT NULL,       -- 'ok' or what went wrong
  duration_s REAL, width INTEGER, height INTEGER, hdr INTEGER, has_audio INTEGER, step_s REAL,
  samples BLOB,                                             -- float32 rows, columns in video_scan.COLUMNS
  sound BLOB,                                               -- float32 rows, see video_sound.timeline
  copy_s REAL, work_s REAL, scanned_at TEXT);
CREATE TABLE IF NOT EXISTS p_video_span (
  id INTEGER PRIMARY KEY, media_id INTEGER NOT NULL, start_s REAL NOT NULL, end_s REAL NOT NULL,
  confidence REAL NOT NULL,                                 -- mean match score of the child's face
  sure_share REAL NOT NULL,                                 -- share of samples that pass the full matching rule
  face REAL NOT NULL,                                       -- median face size as a share of the short frame edge
  focus_x REAL NOT NULL, focus_y REAL NOT NULL, audio_kind TEXT NOT NULL);
"""
STEP, EDGE = 0.5, 1280
SCALES, MIN_PX = (1280, 640), 24
HOLD_SCORE = 0.40  # a face next to a sure match may be this weak if the child is still its nearest person
COLUMNS = ("t", "state", "score", "x", "y", "w", "h")  # state: 2 sure, 1 held, 0 no child; box normalized 0..1
T, STATE, SCORE, X, Y, W, H = range(7)
FACE_THREADS = 10
VIDEOS = 3  # examined at the same time


@dataclass
class Matcher:
    embed: facelib.Embedder
    refs: np.ndarray
    groups: list[int]
    person: dict[int, str]

    @classmethod
    def load(cls, db):
        person = gapfill.people(db)
        rows, emb = gapfill.load_refs(db, gapfill.MODEL, "ref")
        groups = [r[1] for r in rows]
        if "child" not in {person[g] for g in groups}:
            raise SystemExit("no reference face of the child: run gapfill.py refs, and check the group roles")
        return cls(facelib.Embedder(gapfill.MODEL), emb, groups, person)

    def __call__(self, crops):
        """(is the child, may be the child, score) per face, with the thresholds of gapfill.py."""
        if not crops:
            return []
        who, score, lead, _ = gapfill.match(self.embed(crops), self.refs, self.groups, self.person)
        child = who == "child"
        sure = child & (score >= gapfill.THRESHOLD) & (lead >= gapfill.MARGIN)
        return list(zip(sure.tolist(), (child & (score >= HOLD_SCORE)).tolist(), score.tolist()))


def look(frames, matcher: Matcher, pool) -> np.ndarray:
    """One row per sample: the best candidate for the child in that frame. Frames are dropped batch by batch."""
    rows, batch = [], []

    def find(item):
        t, rgb = item
        return t, rgb.shape, [(f, facelib.align(rgb, f.marks)) for f in facelib.detect(rgb, gapfill.MIN_SCORE, SCALES, MIN_PX)]

    def flush():
        found = list(pool.map(find, batch))
        verdicts = iter(matcher([crop for _, _, fs in found for _, crop in fs]))
        for t, (h, w, _), fs in found:
            seen = [(sure, maybe, score, f.box) for (f, _), (sure, maybe, score) in zip(fs, verdicts)]
            best = max((s for s in seen if s[1]), key=lambda s: s[:3], default=None)
            if best:
                x, y, bw, bh = best[3]
                rows.append((t, 2 if best[0] else 1, best[2], x / w, y / h, bw / w, bh / h))
            else:
                rows.append((t, 0, 0, 0, 0, 0, 0))
        batch.clear()

    for item in frames:
        batch.append(item)
        if len(batch) == 32:
            flush()
    flush()
    return np.array(rows, np.float32).reshape(-1, len(COLUMNS))


def same_place(a, b) -> bool:
    """Could these two boxes be one face a moment apart?"""
    size = max(a[W], b[W])
    return (abs(a[X] + a[W] / 2 - b[X] - b[W] / 2) < 1.5 * size and abs(a[Y] + a[H] / 2 - b[Y] - b[H] / 2) < 1.5 * max(a[H], b[H])
            and min(a[W], b[W]) > size / 2)


def find_spans(s: np.ndarray) -> list[tuple[int, int]]:
    """First and last sample of every stretch with the child. It needs two sure matches. A weaker match counts
    when it carries on from a counted one, and a single empty sample between two of them is bridged."""
    n = len(s)
    on = s[:, STATE] == 2
    for order, back in ((range(1, n), -1), (range(n - 2, -1, -1), 1)):
        for i in order:
            if not on[i] and s[i, STATE] == 1 and on[i + back] and same_place(s[i], s[i + back]):
                on[i] = True
    filled = on.copy()
    for i in range(1, n - 1):
        if not on[i] and on[i - 1] and on[i + 1] and same_place(s[i - 1], s[i + 1]):
            filled[i] = True
    edges = np.flatnonzero(np.diff(np.concatenate([[0], filled.astype(int), [0]])))
    return [(a, b - 1) for a, b in zip(edges[::2].tolist(), edges[1::2].tolist()) if (s[a:b, STATE] == 2).sum() >= 2]


def describe(s: np.ndarray, short: float, long: float, portrait: bool) -> dict:
    """Confidence, face size and focus of a run of samples."""
    seen = s[s[:, STATE] > 0]
    width, height = (short, long) if portrait else (long, short)
    return dict(confidence=float(seen[:, SCORE].mean()), sure_share=float((s[:, STATE] == 2).mean()),
                face=float(np.median(np.sqrt(seen[:, W] * width * seen[:, H] * height)) / short),
                focus_x=float(np.clip(np.median(seen[:, X] + seen[:, W] / 2), 0, 1)),
                focus_y=float(np.clip(np.median(seen[:, Y] + seen[:, H] / 2), 0, 1)))


def sound_rows(timeline: np.ndarray, start: float, end: float) -> np.ndarray:
    """Timeline rows that lie inside start..end, at least one."""
    a = int(np.ceil(start / sound.HOP - 1e-6))
    b = int(np.floor((end - sound.WINDOW) / sound.HOP + 1e-6)) + 1
    return timeline[a:max(b, a + 1)]


def scan_file(path: Path, matcher: Matcher, pool, step: float = STEP) -> dict:
    info = media.probe(path)
    samples = look(media.frames(path, info, EDGE, step), matcher, pool)
    spans = find_spans(samples)
    line = sound.timeline(media.audio(path, info), pool) if spans else np.zeros((0, sound.WIDTH), np.float32)
    dims = min(info.width, info.height), max(info.width, info.height), info.height > info.width
    return dict(info=info, step=step, samples=samples, sound=line, spans=[
        dict(start_s=float(samples[a, T]), end_s=float(samples[b, T]), **describe(samples[a:b + 1], *dims),
             audio_kind=sound.classify(sound_rows(line, samples[a, T], samples[b, T]))) for a, b in spans])


def store(db, media_id: int, status: str, got: dict | None, copy_s: float, work_s: float) -> None:
    row = (None,) * 8
    spans = []
    if got:
        i = got["info"]
        row = (i.duration, i.width, i.height, i.hdr, i.audio is not None, got["step"], got["samples"].tobytes(), got["sound"].tobytes())
        spans = [(media_id, *s.values()) for s in got["spans"]]
    gapfill.write(db, [
        ("DELETE FROM p_video_span WHERE media_id=?", [(media_id,)]),
        ("INSERT OR REPLACE INTO p_video_scan VALUES (?,?,?,?,?,?,?,?,?,?,?,?,datetime('now','localtime'))", [(media_id, status, *row, copy_s, work_s)]),
        ("INSERT INTO p_video_span (media_id, start_s, end_s, confidence, sure_share, face, focus_x, focus_y, audio_kind) VALUES (?,?,?,?,?,?,?,?,?)", spans)])


def todo(db, ids: list[int] | None, max_priority: int, retry: bool) -> list[tuple[int, str]]:
    done = {m for m, s in db.execute("SELECT media_id, status FROM p_video_scan") if s == "ok" or not retry}
    banned = {m for m, in db.execute("SELECT media_id FROM media_decisions WHERE decision='ban'")}
    if ids is None:
        rows = db.execute("SELECT m.id, m.path FROM p_video_plan p JOIN media m ON m.id=p.media_id "
                          "WHERE p.priority<=? AND p.scan_rank IS NOT NULL ORDER BY p.scan_rank", (max_priority,)).fetchall()
    else:
        path = dict(db.execute("SELECT id, path FROM media WHERE kind='video'"))
        if unknown := [i for i in ids if i not in path]:
            raise SystemExit(f"not videos: {unknown[:10]}")
        unsafe = gapfill.case_twins(db)
        rows = [(i, path[i]) for i in dict.fromkeys(ids) if path[i] not in unsafe]
    return [r for r in rows if r[0] not in done and r[0] not in banned]


def work_dir():
    """An empty folder for working copies and the lock that keeps a second scan out. Clears what a killed scan left behind."""
    d = gfdb.GF_DATA / "tmp-video"
    d.mkdir(exist_ok=True)
    lock = open(gfdb.GF_DATA / ".video_scan.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise SystemExit("another video scan is running")
    for f in d.iterdir():
        f.unlink()
    return d, lock


def scan(db, jobs: list[tuple[int, str]], budget_s: float) -> int:
    media.need_nas()
    matcher = Matcher.load(db)
    tmp, lock = work_dir()
    start, stats, footage, code = time.time(), Counter(), 0.0, 0

    def fetch(job):
        dst = tmp / f"{job[0]}{Path(job[1]).suffix}"
        return dst, media.copy_local(gfdb.NAS_ROOT / job[1], dst)

    def examine(copying):
        """(status, findings, copy seconds, work seconds) of one video."""
        try:
            dst, copy_s = copying.result()
        except media.BadMedia as e:
            return str(e), None, None, 0.0
        t = time.time()
        try:
            return "ok", scan_file(dst, matcher, pool), copy_s, time.time() - t
        except media.BadMedia as e:
            return str(e), None, copy_s, time.time() - t
        finally:
            dst.unlink(missing_ok=True)

    try:
        with ThreadPoolExecutor(FACE_THREADS) as pool, ThreadPoolExecutor(1) as reader, ThreadPoolExecutor(VIDEOS) as workers:
            # One file is copied at a time, a few are examined side by side; each result is stored when it is
            # ready, so one long video does not hold up the copying of the next ones.
            waiting, queue, n = {}, iter(jobs), 0
            while True:
                while len(waiting) < VIDEOS + 3 and time.time() - start < budget_s and (job := next(queue, None)):
                    waiting[workers.submit(examine, reader.submit(fetch, job))] = job[0]
                if not waiting:
                    break
                for future in wait(waiting, return_when=FIRST_COMPLETED).done:
                    media_id = waiting.pop(future)
                    status, got, copy_s, work_s = future.result()
                    store(db, media_id, status, got, copy_s, work_s)
                    n += 1
                    stats["ok" if got else "skipped: " + status] += 1
                    if got:
                        footage += got["info"].duration
                        stats["with the child"] += bool(got["spans"])
                    if n % 25 == 0:
                        print(f"{n} of {len(jobs)}, {footage / 3600:.2f} h of video, {time.time() - start:.0f}s", flush=True)
    except media.NasGone:
        print("NAS_ROOT went away; run the same command again when it is back")
        code = 3
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        lock.close()
    left = len(jobs) - stats["ok"] - sum(v for k, v in stats.items() if k.startswith("skipped"))
    print(f"scan: {dict(stats)}, {footage / 3600:.2f} h of video, left {left}, {time.time() - start:.0f}s")
    return code


def open_db() -> sqlite3.Connection:
    import video_plan
    db = gapfill.open_db()
    db.executescript(video_plan.SCHEMA + SCHEMA)
    return db


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--budget", type=float, default=7200)
    p.add_argument("--max-priority", type=int, default=3)
    p.add_argument("--ids", type=Path)
    p.add_argument("--retry", action="store_true")
    a = p.parse_args()
    db = open_db()
    ids = [int(x) for x in a.ids.read_text().split()] if a.ids else None
    jobs = todo(db, ids, a.max_priority, a.retry)
    if not jobs:
        print("nothing left to scan")
        return 0
    code = scan(db, jobs, a.budget)
    # A copy that hangs on a dead share must not keep the process alive.
    sys.stdout.flush()
    if code:
        os._exit(code)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
