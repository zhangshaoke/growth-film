"""Pick excerpts of 3 to 8 seconds with the child, write them to `clips`, and cut them for the film engine.

  clips.py choose [--per-month 8]              choose and score excerpts, transcribe speech, write `clips` rows (needs the NAS)
  clips.py live --ids FILE                     normalize $GF_DATA/motion/<media_id>.mov for these Live Photos (no NAS)
  clips.py cut [--per-month 5] [--ids FILE]    cut the best excerpts per age month, or these clip ids (needs the NAS)

Every step skips finished work. Clip ids never change once written. Transcripts go only into clips.speech_text.
Files are H.264 + AAC, SDR BT.709, upright, 30 fps, long edge at most 1920; the sound keeps its level.
Exit codes: 0 done, 1 some items failed (counted in the output), 3 the NAS went away.
"""
import argparse
import json
import sys
import time
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

import numpy as np

import gapfill
import gfdb
import score
import video_media as media
import video_scan as vs
import video_sound as sound

SCHEMA = """
CREATE TABLE IF NOT EXISTS p_video_clip (
  clip_id INTEGER PRIMARY KEY, media_id INTEGER NOT NULL, source TEXT NOT NULL CHECK (source IN ('excerpt','live')),
  plan_start_s REAL NOT NULL, plan_end_s REAL NOT NULL,     -- the window before its edges were moved; the re-run key
  focus_x REAL, focus_y REAL, face REAL, confidence REAL,   -- focus is the `focus` value of a storyboard shot
  status TEXT NOT NULL DEFAULT 'chosen',                    -- 'chosen' | 'cut' | what went wrong
  UNIQUE (media_id, source, plan_start_s, plan_end_s));
"""
FPS, MIN_S, MAX_S = 30, 3.0, 8.0
PER_VIDEO = 3
KIND_BONUS = {"laugh": 0.30, "speech": 0.25, "ambient": 0.05, "silent": 0.0}


# --- choosing ----------------------------------------------------------------------------------------

def windows(samples: np.ndarray, line: np.ndarray, spans, info) -> list[dict]:
    """The best windows of one video that do not overlap, best first."""
    step = float(samples[1, 0] - samples[0, 0]) if len(samples) > 1 else 1.0
    dims = min(info[:2]), max(info[:2]), info[1] > info[0]
    found = []
    for start, end in spans:
        first, last = round(start / step), round(end / step)
        for a in range(first, last):
            for seconds in range(int(MIN_S), int(MAX_S) + 1):
                b = a + round(seconds / step)
                if b > last:
                    break
                rows = vs.sound_rows(line, a * step, b * step)
                d = vs.describe(samples[a:b + 1], *dims)
                kind = sound.classify(rows)
                voiced = float((rows[:, sound.SPEECH] >= sound.SPEECH_MIN).mean()) if len(rows) else 0.0
                childlike = float(rows[:, sound.CHILD_VOICE].max()) if len(rows) else 0.0
                points = (0.30 * min(1, d["confidence"] / 0.8) * d["sure_share"] + 0.25 * min(1, d["face"] / 0.35)
                         + KIND_BONUS[kind] * (voiced if kind == "speech" else 1) + 0.15 * min(1, childlike / 0.5)
                         - 0.01 * abs(seconds - 5))
                found.append(dict(start=a * step, end=b * step, span=(start, end), kind=kind, score=round(points, 4),
                                  speech=voiced > 0, **d))
    picked = []
    for w in sorted(found, key=lambda w: (-w["score"], w["start"])):
        if all(w["end"] <= p["start"] or w["start"] >= p["end"] for p in picked):
            picked.append(w)
        if len(picked) == PER_VIDEO:
            break
    return picked


def edges(start, end, span, words, samples, offset, reach=1.2) -> tuple[float, float] | None:
    """Move both edges to the quietest nearby point outside a word, inside the span and within 3 to 8 seconds.
    `words` and `samples` start at `offset`. None when no start outside a word exists."""
    grid = 1 / FPS
    words = [(a + offset, b + offset) for a, b, *_ in words]

    def spots(around):
        out = []
        for k in range(int(np.ceil(max(span[0], around - reach) / grid - 1e-6)), int(np.floor(min(span[1], around + reach) / grid + 1e-6)) + 1):
            t = k * grid
            i = round((t - offset) * media.AUDIO_HZ)
            near = samples[max(0, i - 640):max(0, i + 640)]  # 40 ms on either side
            inside = any(a + 0.02 < t < b - 0.02 for a, b in words)
            cost = max(sound.level_db(near), -70) / 10 + abs(t - around) / reach
            out.append((inside, cost, t))
        return out

    starts = sorted(s for s in spots(start) if not s[0])
    for (_, c0, a) in starts:
        fits = [e for e in spots(end) if MIN_S - 1e-6 <= e[2] - a <= MAX_S + 1e-6]
        if fits:
            return a, min(fits)[2]  # an end inside a word loses to any end outside one
    return None


def birthday(db) -> date:
    return date.fromisoformat(db.execute("SELECT value FROM meta WHERE key='child_birthday'").fetchone()[0])


def choose(db, per_month: int, language: str) -> int:
    media.need_nas()
    pool, born = defaultdict(list), birthday(db)
    rows = db.execute("""SELECT s.media_id, m.path, m.taken_at, s.duration_s, s.width, s.height, s.samples, s.sound FROM p_video_scan s
        JOIN media m ON m.id=s.media_id WHERE s.status='ok' AND s.media_id IN (SELECT media_id FROM p_video_span)
        AND s.media_id NOT IN (SELECT media_id FROM media_decisions WHERE decision='ban') ORDER BY s.media_id""").fetchall()
    for mid, path, taken, dur, w, h, samples, line in rows:
        spans = db.execute("SELECT start_s, end_s FROM p_video_span WHERE media_id=? ORDER BY start_s", (mid,)).fetchall()
        for win in windows(np.frombuffer(samples, np.float32).reshape(-1, len(vs.COLUMNS)), np.frombuffer(line, np.float32).reshape(-1, sound.WIDTH), spans, (w, h)):
            pool[score.age_month(taken, born)].append((mid, path, dur, win))
    known = set(db.execute("SELECT media_id, plan_start_s, plan_end_s FROM p_video_clip WHERE source='excerpt'"))
    stats, start = Counter(), time.time()
    for month in sorted(pool):
        best = sorted(pool[month], key=lambda c: (-c[3]["score"], c[0], c[3]["start"]))[:per_month]
        for mid, path, dur, win in best:
            if (mid, win["start"], win["end"]) in known:
                stats["already chosen"] += 1
                continue
            try:
                row = refine(gfdb.NAS_ROOT / path, dur, win, language)
            except media.NasGone:
                print(f"NAS_ROOT went away; run again when it is back. {dict(stats)}")
                return 3
            except media.BadMedia as e:
                stats[f"skipped: {e}"] += 1
                continue
            if row is None:
                stats["skipped: no start outside a word"] += 1
                continue
            add(db, mid, "excerpt", win, row)
            stats[row["kind"]] += 1
    print(f"choose: {dict(stats)}, {len(pool)} age months, {time.time() - start:.0f}s")
    return 1 if any(k.startswith("skipped: ff") for k in stats) else 0


def refine(path, duration, win, language) -> dict | None:
    """Final edges, sound kind and words of one window, from the original's sound around it."""
    pad = 2.0
    offset = max(0.0, win["start"] - pad)
    if not path.is_file():
        raise media.BadMedia("file is missing") if media.nas_ok() else media.NasGone()
    samples = media.audio(path, media.probe(path), offset, min(duration, win["end"] + pad) - offset)
    words = sound.transcribe(samples, language) if win["speech"] and len(samples) else []
    cut = edges(win["start"], win["end"], win["span"], words, samples, offset)
    if cut is None:
        return None
    a, b = cut
    inside = samples[round((a - offset) * media.AUDIO_HZ):round((b - offset) * media.AUDIO_HZ)]
    said = "".join(w for s, e, w in words if a <= (s + e) / 2 + offset < b).strip()
    return dict(start=a, end=b, kind=sound.classify(sound.timeline(inside)), text=said or None)


def add(db, media_id: int, source: str, win: dict, row: dict, has_child: int = 1) -> int:
    db.execute("BEGIN IMMEDIATE")
    try:
        cid = db.execute("INSERT INTO clips (media_id, start_s, end_s, has_child, audio_kind, speech_text, score) VALUES (?,?,?,?,?,?,?)",
                         (media_id, round(row["start"], 4), round(row["end"], 4), has_child, row["kind"], row["text"], win.get("score"))).lastrowid
        db.execute("INSERT INTO p_video_clip (clip_id, media_id, source, plan_start_s, plan_end_s, focus_x, focus_y, face, confidence) VALUES (?,?,?,?,?,?,?,?,?)",
                   (cid, media_id, source, win["start"], win["end"], win.get("focus_x"), win.get("focus_y"), win.get("face"), win.get("confidence")))
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        raise
    return cid


# --- cutting -----------------------------------------------------------------------------------------

def encode(src: Path, dst: Path, start: float, length: float) -> None:
    """Write start..start+length of src to dst in the film engine's format. The name appears only when it is complete."""
    info = media.probe(src)
    count = round(length * FPS)
    size = media.fit(info, 1920)
    # A file may end a moment early; the last frame is held for at most 3 frames, a larger gap is an error below.
    video = f"[0:V:0]fps={FPS}:start_time=0,{media.sdr_chain(info, size)},tpad=stop_mode=clone:stop=3,trim=end_frame={count}," \
            "sidedata=mode=delete[v]"
    layout = "mono" if info.channels == 1 else "stereo"
    source = f"[0:{info.audio}]aresample=48000:async=1:first_pts=0,aformat=channel_layouts={layout},apad" if info.audio is not None \
        else "anullsrc=r=48000:cl=stereo"
    part = dst.with_name(f".{dst.stem}.part.mp4")
    try:
        media.run([*media.FF, "-y", "-ss", f"{start:.4f}", "-i", src, "-filter_complex", f"{video};{source},atrim=end={count / FPS:.6f}[a]",
                   "-map", "[v]", "-map", "[a]", "-map_metadata", "-1", "-map_chapters", "-1", "-dn",
                   "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-profile:v", "high", "-g", FPS, "-r", FPS,
                   "-color_range", "tv", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
                   # Apple's encoder: ffmpeg 9.1's own `aac` can loop forever on digital silence followed by sound.
                   "-c:a", "aac_at", "-b:a", "192k" if layout == "stereo" else "96k", "-movflags", "+faststart", part], 180)
        if problems := check_file(part, count / FPS):
            raise media.BadMedia("output: " + ", ".join(problems))
        part.rename(dst)
    finally:
        part.unlink(missing_ok=True)


def check_file(path: Path, length: float) -> list[str]:
    """What is wrong with a normalized clip; empty when it meets the contract."""
    d = json.loads(media.run(["ffprobe", "-v", "error", "-count_packets", "-show_streams", "-show_format", "-of", "json", path], 120))
    v = [s for s in d["streams"] if s["codec_type"] == "video"]
    a = [s for s in d["streams"] if s["codec_type"] == "audio"]
    if len(v) != 1 or len(a) != 1 or len(d["streams"]) != 2:
        return ["not exactly one video and one audio stream"]
    v, a = v[0], a[0]
    return [name for name, bad in {
        "video codec": v["codec_name"] != "h264" or v["pix_fmt"] != "yuv420p",
        "audio codec": a["codec_name"] != "aac",
        "not SDR": (v.get("color_transfer"), v.get("color_primaries"), v.get("color_space"), v.get("color_range")) != ("bt709", "bt709", "bt709", "tv"),
        "HDR or rotation data left": bool(v.get("side_data_list")),
        "frame rate": v["r_frame_rate"] != f"{FPS}/1" or v["avg_frame_rate"] != f"{FPS}/1",
        "size": max(v["width"], v["height"]) > 1920,
        "length": abs(int(v["nb_read_packets"]) / FPS - length) > 1 / FPS + 1e-6 or abs(float(a["duration"]) - length) > 0.05,
        "location or other tags": any("location" in k.lower() or "creation" in k.lower() for k in d["format"].get("tags", {})),
    }.items() if bad]


def finish(db, cid: int, status: str) -> None:
    path = f"clips/{cid}.mp4" if status == "cut" else None
    gapfill.write(db, [("UPDATE clips SET clip_path=? WHERE id=?", [(path, cid)]), ("UPDATE p_video_clip SET status=? WHERE clip_id=?", [(status, cid)])])


def cut(db, per_month: int, ids: list[int] | None) -> int:
    media.need_nas()
    rows = db.execute("""SELECT c.id, m.path, c.start_s, c.end_s, m.taken_at, c.clip_path FROM clips c JOIN p_video_clip p ON p.clip_id=c.id
        JOIN media m ON m.id=c.media_id WHERE p.source='excerpt' AND m.id NOT IN (SELECT media_id FROM media_decisions WHERE decision='ban')
        ORDER BY c.score DESC, c.id""").fetchall()
    if ids is None:
        rank, wanted, born = Counter(), [], birthday(db)
        for r in rows:
            month = score.age_month(r[4], born)
            rank[month] += 1
            if rank[month] <= per_month:
                wanted.append(r)
    else:
        by_id = {r[0]: r for r in rows}
        if missing := [i for i in ids if i not in by_id]:
            raise SystemExit(f"no such excerpt, or banned: {missing[:10]}")
        wanted = [by_id[i] for i in dict.fromkeys(ids)]
    stats, start = Counter(), time.time()
    for cid, path, a, b, _, have in wanted:
        if have and (gfdb.GF_DATA / have).is_file():
            stats["already cut"] += 1
            continue
        src = gfdb.NAS_ROOT / path
        try:
            if not src.is_file():
                raise media.BadMedia("file is missing") if media.nas_ok() else media.NasGone()
            encode(src, gfdb.GF_DATA / f"clips/{cid}.mp4", a, b - a)
            status = "cut"
        except media.NasGone:
            print(f"NAS_ROOT went away; run again when it is back. {dict(stats)}")
            return 3
        except media.BadMedia as e:
            status = str(e)
        finish(db, cid, status)
        stats[status] += 1
    print(f"cut: {dict(stats)}, {time.time() - start:.0f}s")
    return 1 if set(stats) - {"cut", "already cut"} else 0


def live(db, ids: list[int]) -> int:
    """Whole Live Photo motion files from $GF_DATA/motion. has_child and the focus come from the still's faces."""
    stats, start = Counter(), time.time()
    kinds = dict(db.execute("SELECT id, kind FROM media"))
    banned = {m for m, in db.execute("SELECT media_id FROM media_decisions WHERE decision='ban'")}
    for mid in dict.fromkeys(ids):
        src = gfdb.GF_DATA / f"motion/{mid}.mov"
        if kinds.get(mid) != "live" or mid in banned or not src.is_file():
            stats["skipped: " + ("not a Live Photo" if kinds.get(mid) != "live" else "banned" if mid in banned else "motion file is missing")] += 1
            continue
        old = db.execute("SELECT p.clip_id, c.clip_path, c.end_s FROM p_video_clip p JOIN clips c ON c.id=p.clip_id WHERE p.media_id=? AND p.source='live'", (mid,)).fetchone()
        if old and old[1] and (gfdb.GF_DATA / old[1]).is_file():
            stats["already done"] += 1
            continue
        cid = old and old[0]
        try:
            info = media.probe(src)
            length = int(info.duration * FPS + 0.01) / FPS
            if length < 0.5:
                raise media.BadMedia("motion shorter than half a second")
            if old:
                length = old[2]
            else:
                face = db.execute("""SELECT x+w/2, y+h/2, w, h FROM faces JOIN group_decisions g ON g.group_id=faces.group_id AND g.role='child'
                                     WHERE media_id=? AND x IS NOT NULL ORDER BY w*h DESC LIMIT 1""", (mid,)).fetchone()
                has = db.execute("SELECT count(*) FROM faces JOIN group_decisions g ON g.group_id=faces.group_id AND g.role='child' WHERE media_id=?", (mid,)).fetchone()[0]
                win = dict(start=0.0, end=length)
                if face:
                    k = info.width / info.height
                    win |= dict(focus_x=min(1, max(0, face[0])), focus_y=min(1, max(0, face[1])), face=float(np.sqrt(face[2] * face[3] * max(k, 1 / k))))
                line = sound.timeline(media.audio(src, info))
                cid = add(db, mid, "live", win, dict(start=0.0, end=length, kind=sound.classify(line), text=None), int(has > 0))
            encode(src, gfdb.GF_DATA / f"clips/{cid}.mp4", 0, length)
            finish(db, cid, "cut")
            stats["normalized"] += 1
        except media.BadMedia as e:
            if cid:
                finish(db, cid, str(e))
            stats[f"failed: {e}"] += 1
    print(f"live: {dict(stats)}, {time.time() - start:.0f}s")
    return 0 if set(stats) <= {"normalized", "already done"} else 1


def open_db():
    db = vs.open_db()
    db.executescript(SCHEMA)
    (gfdb.GF_DATA / "clips").mkdir(exist_ok=True)
    return db


def read_ids(path: Path) -> list[int]:
    return [int(x) for x in path.read_text().split()]


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="step", required=True)
    c = sub.add_parser("choose")
    c.add_argument("--per-month", type=int, default=8)
    c.add_argument("--language", default="zh")
    c = sub.add_parser("cut")
    c.add_argument("--per-month", type=int, default=5)
    c.add_argument("--ids", type=Path)
    c = sub.add_parser("live")
    c.add_argument("--ids", type=Path, required=True)
    a = p.parse_args()
    db = open_db()
    if a.step == "choose":
        return choose(db, a.per_month, a.language)
    if a.step == "cut":
        return cut(db, a.per_month, a.ids and read_ids(a.ids))
    return live(db, read_ids(a.ids))


if __name__ == "__main__":
    sys.exit(main())
