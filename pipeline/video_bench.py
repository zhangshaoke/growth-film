"""Measure what a face scan of the videos would cost. Prints aggregate numbers; writes nothing to index.db.

  video_bench.py [count]
"""
import json
import random
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

import facelib
import gfdb
import scan
from gapfill import MIN_SCORE, case_twins

EDGE, RATES = 1280, (0.5, 1, 2)


def pick(db, count):
    """Two thirds from pictures/, one third from VIDEO_FOLDER, spread evenly over the length ranking."""
    rng, out, unsafe = random.Random(3), [], case_twins(db)
    for top, n in (("pictures", count * 2 // 3), (gfdb.VIDEO_FOLDER, count - count * 2 // 3)):
        rows = [r for r in db.execute("SELECT path, duration_s, bytes FROM media WHERE kind='video' AND duration_s>=2 AND path LIKE ? "
                                      "ORDER BY duration_s, id", (top + "/%",)) if r[0] not in unsafe]
        for i in range(n):
            a, b = i * len(rows) // n, (i + 1) * len(rows) // n
            out.append(rows[rng.randrange(a, b)])
    return out


def frames(path, size, extra_in=(), vf=""):
    """Yield RGB frames decoded with the Mac's hardware decoder."""
    w, h = size
    cmd = ["ffmpeg", "-v", "error", "-nostdin", "-hwaccel", "videotoolbox", *extra_in, "-i", str(path), "-map", "0:v:0", "-an",
           "-fps_mode", "passthrough", "-vf", f"{vf}scale={w}:{h}", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    while len(buf := p.stdout.read(w * h * 3)) == w * h * 3:
        yield np.frombuffer(buf, np.uint8).reshape(h, w, 3)
    if p.wait():
        raise RuntimeError("ffmpeg failed")


def probe(path):
    s = json.loads(subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
        "stream=width,height:stream_side_data=rotation:format=duration", "-of", "json", str(path)],
        capture_output=True, text=True, check=True).stdout)
    st = s["streams"][0]
    w, h = st["width"], st["height"]
    if any(abs(int(d.get("rotation", 0))) % 180 == 90 for d in st.get("side_data_list", [])):
        w, h = h, w
    k = min(1, EDGE / max(w, h))
    return (int(w * k) // 2 * 2, int(h * k) // 2 * 2), float(s["format"]["duration"])


def main() -> None:
    db = gfdb.connect()
    embed = facelib.Embedder("auraface")
    embed([np.zeros((112, 112, 3), np.uint8)])
    tot = dict(read_s=0.0, bytes=0, footage_s=0.0, detect_s=0.0, embed_s=0.0, frames=0, faces=0, failed=0, keyframes=0,
               decode={r: 0.0 for r in RATES}, key_decode_s=0.0, with_face=0)
    picked = pick(db, int(sys.argv[1]) if len(sys.argv) > 1 else 30)
    lengths = []
    with tempfile.TemporaryDirectory(dir=gfdb.GF_DATA) as tmp:
        for path, _, _ in picked:
            local = Path(tmp) / ("v" + Path(path).suffix)
            t = time.time()
            data = (gfdb.NAS_ROOT / path).read_bytes()
            tot["read_s"] += time.time() - t
            tot["bytes"] += len(data)
            local.write_bytes(data)
            try:
                size, dur = probe(local)
                for r in RATES:
                    t = time.time()
                    kept = list(frames(local, size, vf=f"fps={r},"))
                    tot["decode"][r] += time.time() - t
                t = time.time()
                tot["keyframes"] += sum(1 for _ in frames(local, size, ("-skip_frame", "nokey")))
                tot["key_decode_s"] += time.time() - t
            except (RuntimeError, subprocess.CalledProcessError, KeyError, IndexError):
                tot["failed"] += 1
                continue
            t = time.time()
            found = [(f, facelib.detect(f, MIN_SCORE, (1280, 640), 24)) for f in kept]
            tot["detect_s"] += time.time() - t
            t = time.time()
            crops = [facelib.align(f, x.marks) for f, xs in found for x in xs]
            embed(crops)
            tot["embed_s"] += time.time() - t
            tot["frames"] += len(kept)
            tot["faces"] += len(crops)
            tot["with_face"] += bool(crops)
            tot["footage_s"] += dur
            lengths.append(round(dur))
    print("videos", len(picked), "lengths s", sorted(lengths))
    print(json.dumps(tot, indent=1))
    minutes = tot["footage_s"] / 60
    mbps = tot["bytes"] / tot["read_s"] / 1e6
    per_frame = (tot["detect_s"] + tot["embed_s"]) / tot["frames"]
    print(f"read {mbps:.1f} MB/s, {1000 * per_frame:.0f} ms per frame for detection and embedding")
    size = {p: s for p, s, _ in scan.walk(gfdb.NAS_ROOT)}
    sets = {kind: db.execute(f"SELECT {col}, coalesce(duration_s, 3) FROM media WHERE kind=?", (kind,)).fetchall()
            for kind, col in (("video", "path"), ("live", "live_video_path"))}
    print("\n| set | files | minutes | GB | sampling | read h | decode h | faces h | total h |\n" + "|---" * 9 + "|")
    for kind, rows in sets.items():
        mins, gb = sum(d for _, d in rows) / 60, sum(size[p] for p, _ in rows) / 1e9
        read = gb * 1000 / mbps / 3600
        for r in RATES:
            dec = tot["decode"][r] / minutes * mins / 3600
            det = mins * 60 * r * per_frame / 3600
            print(f"| {kind} | {len(rows)} | {mins:.0f} | {gb:.0f} | {r}/s | {read:.1f} | {dec:.1f} | {det:.1f} | {read + dec + det:.1f} |")
        dec = tot["key_decode_s"] / minutes * mins / 3600
        det = tot["keyframes"] / minutes * mins * per_frame / 3600
        print(f"| {kind} | {len(rows)} | {mins:.0f} | {gb:.0f} | keyframes ({tot['keyframes'] / tot['footage_s']:.1f}/s) | {read:.1f} | {dec:.1f} | {det:.1f} | {read + dec + det:.1f} |")


if __name__ == "__main__":
    main()
