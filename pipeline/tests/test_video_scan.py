"""Spans, planning, restarts. The face tests composite existing local face crops onto generated frames by script; nobody
looks at them, they live in a temporary folder and are deleted at the end."""
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import cv2
import numpy as np
import pytest
from PIL import Image

import facelib
import gapfill
import gfdb
import verify_video
import video_media as media
import video_plan
import video_scan as vs

REAL = gfdb.GF_DATA
needs_faces = pytest.mark.skipif(not (REAL / "index.db").exists() or not (REAL / "models/yamnet.tflite").exists(), reason="no local face data")


def sample(t, state, x=0.4, score=0.7):
    return (t, state, score if state else 0, x, .3, .1, .15)


def spans(states, xs=None):
    s = np.array([sample(i * .5, v, xs[i] if xs else .4) for i, v in enumerate(states)], np.float32)
    return vs.find_spans(s)


def test_span_rules():
    assert spans([0, 2, 2, 2, 0]) == [(1, 3)]
    assert spans([0, 2, 0, 2, 0, 0, 2, 2]) == [(1, 3), (6, 7)]      # one gap is bridged, two are not
    assert spans([1, 1, 2, 2, 1, 0, 1]) == [(0, 4)]                  # weak matches only extend
    assert spans([1, 1, 1, 1]) == [] and spans([0, 2, 0, 0]) == []   # one sure match is not enough
    assert spans([2, 2, 1, 1], [.4, .4, .8, .8]) == [(0, 1)]         # a weak face elsewhere is somebody else
    assert spans([2, 2, 0, 2, 2], [.1, .1, 0, .8, .8]) == [(0, 1), (3, 4)]


def test_plan_bands_and_order(tmp_path, monkeypatch):
    monkeypatch.setattr(gfdb, "GF_DATA", tmp_path)
    db = vs.open_db()
    db.execute("INSERT INTO meta VALUES ('child_birthday','2018-10-01')")
    db.execute("INSERT INTO face_groups (id, face_count, media_count) VALUES (7,0,0)")
    db.execute("INSERT INTO group_decisions VALUES (7,'child','t')")

    def add(i, kind, taken, name=None, dur=20):
        db.execute("INSERT INTO media (id, path, kind, taken_at, taken_src, duration_s, bytes) VALUES (?,?,?,?,'filename',?,?)",
                   (i, f"pictures/{name or i}.mov", kind, taken, dur if kind == "video" else None, 1000 if i in (10, 17) else i))
    for i, t in enumerate(("2019-02-01T10:00:00", "2019-02-01T10:01:00", "2019-03-01T10:00:00"), 1):
        add(i, "photo", t)
        db.execute("INSERT INTO faces (id, media_id, group_id, source) VALUES (?,?,7,'qumagie')", (i, i))
    for i, t, *more in ((10, "2019-02-01T10:05:00"), (11, "2019-02-01T10:40:00"), (12, "2019-02-01T20:00:00"), (13, "2019-04-01T10:00:00"),
                        (14, "2018-02-01T10:00:00"), (15, "2019-02-01T10:00:00", "s", 2), (16, "2019-03-01T10:01:00"), (17, "2019-02-01T20:00:00"),
                        (18, "2019-02-01T10:00:30")):
        add(i, "video", t, *more)
    video_plan.build(db)
    got = {m: (p, r) for m, p, r in db.execute("SELECT media_id, priority, scan_rank FROM p_video_plan")}
    assert {m: p for m, (p, _) in got.items()} == {10: 1, 11: 2, 12: 3, 13: 4, 14: 9, 15: 9, 16: 1, 17: 9, 18: 1}
    # One of each month first: the best of May, the only one of June, then May again.
    assert sorted((r, m) for m, (_, r) in got.items() if r)[:4] == [(1, 18), (2, 16), (3, 10), (4, 11)]


# --- with faces ----------------------------------------------------------------------------------------

@pytest.fixture(scope="module")
def data():
    """A private copy of what matching needs: references, groups, roles. Removed afterwards, whatever happens."""
    root = Path(tempfile.mkdtemp(prefix="gf-video-test-"))
    (root / "data").mkdir()
    (root / "nas/pictures").mkdir(parents=True)
    (root / "data/models").symlink_to(REAL / "models")
    source, copy = sqlite3.connect(f"file:{REAL}/index.db?mode=ro", uri=True), sqlite3.connect(root / "data/index.db")
    source.backup(copy)
    copy.close()
    old = gfdb.GF_DATA, gfdb.NAS_ROOT
    gfdb.GF_DATA, gfdb.NAS_ROOT = root / "data", root / "nas"
    try:
        db = vs.open_db()
        for t in ("p_video_plan", "p_video_scan", "p_video_span"):
            db.execute(f"DELETE FROM {t}")
        yield db
    finally:
        gfdb.GF_DATA, gfdb.NAS_ROOT = old
        shutil.rmtree(root)


def known_faces(db, roles, limit, sure):
    """Hold-out thumbnails of these roles, spread over the years. `sure`: only those the still matcher recognises, because
    these tests are about time, not about recall."""
    rows, emb = gapfill.load_refs(db, gapfill.MODEL, "holdout")
    ref, ref_emb = gapfill.load_refs(db, gapfill.MODEL, "ref")
    person = gapfill.people(db)
    who, score, lead, _ = gapfill.match(emb, ref_emb, [r[1] for r in ref], person)
    pick = [r for r, w, s, l in zip(rows, who, score, lead) if person[r[1]] in roles
            and (not sure or (w == person[r[1]] and s >= 0.6 and l >= gapfill.MARGIN))]
    return [REAL / f"qumagie/facedata/FaceThumb_{r[0]}.jpg" for r in gapfill.spread(pick, limit, lambda r: r[2][:4])]


def composite(path, shows, seconds=12, fps=30, size=(1280, 720)):
    """`shows` is [(face file, on, off)]: the face drifts slowly over a moving pattern while it is on."""
    w, h = size
    yy, xx = np.mgrid[0:h, 0:w]
    faces = [(cv2.resize(np.asarray(Image.open(f).convert("RGB")), (240, 280), interpolation=cv2.INTER_CUBIC), a, b) for f, a, b in shows]
    cmd = ["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}", "-r", str(fps), "-i", "-", "-f", "lavfi", "-i",
           f"sine=440:d={seconds}", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "16", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(path)]
    with subprocess.Popen(cmd, stdin=subprocess.PIPE) as p:
        for n in range(seconds * fps):
            t = n / fps
            base = ((xx + yy + 3 * n) // 8 % 64 + 90).astype(np.uint8)
            frame = np.repeat(base[:, :, None], 3, 2)
            for im, a, b in faces:
                if a <= t < b:
                    x, y = 420 + int(15 * t), 200
                    frame[y:y + 280, x:x + 240] = im
            p.stdin.write(frame.tobytes())
        p.stdin.close()
    assert p.returncode == 0


@pytest.fixture(scope="module")
def matcher(data):
    return vs.Matcher.load(data)


@pytest.fixture(scope="module")
def pool():
    with vs.ThreadPoolExecutor(6) as p:
        yield p


@needs_faces
def test_child_spans_match_the_known_times(data, matcher, pool):
    for face, times in zip(known_faces(data, {"child"}, 4, True), ([(2.2, 8.7)], [(0, 5.1), (7.6, 12)], [(3, 10.4)], [(1.3, 4.9), (6.8, 11.2)])):
        path = gfdb.GF_DATA / "c.mp4"
        composite(path, [(face, a, b) for a, b in times])
        got = vs.scan_file(path, matcher, pool)["spans"]
        path.unlink()
        assert len(got) == len(times)
        for s, (on, off) in zip(got, times):
            assert 0 <= s["start_s"] - on <= vs.STEP and 0 <= off - s["end_s"] <= vs.STEP + 1 / 30
            assert abs(s["focus_y"] - 340 / 720) < 0.1 and 0.3 < s["focus_x"] < 0.6 and s["audio_kind"] == "ambient"


@needs_faces
def test_strangers_give_no_child_span(data, matcher, pool):
    for role in ("mom", "dad", "grandparent", "other"):
        rows = data.execute("""SELECT f.thumb_path FROM faces f JOIN group_decisions g ON g.group_id=f.group_id AND g.role=? WHERE f.source='qumagie'
                               AND f.id NOT IN (SELECT face_id FROM p_ref WHERE split='ref') ORDER BY f.id""", (role,)).fetchall()
        path = gfdb.GF_DATA / "s.mp4"
        few = rows[::max(1, len(rows) // 4)][:4]
        composite(path, [(REAL / f, i * 3, i * 3 + 3) for i, (f,) in enumerate(few)])
        got = vs.scan_file(path, matcher, pool)
        path.unlink()
        assert len(few) >= 2 and got["spans"] == []


def add_video(db, mid, name):
    db.execute("INSERT INTO media (id, path, kind, taken_at, taken_src, duration_s) VALUES (?,?,'video','2020-02-01T10:00:00','filename',6)", (mid, name))


@needs_faces
def test_scan_survives_a_kill_a_missing_file_and_a_lost_nas(data, monkeypatch, capsys):
    face = known_faces(data, {"child"}, 1, True)[0]
    nas = gfdb.NAS_ROOT / "pictures"
    composite(nas / "v0.mp4", [(face, 1, 5)], seconds=6)
    ids = list(range(900001, 900009))
    for i, mid in enumerate(ids):
        if 0 < i < 7:
            shutil.copy(nas / "v0.mp4", nas / f"v{i}.mp4")
        add_video(data, mid, f"pictures/v{i}.mp4")   # v7 does not exist
    (nas / "broken.mp4").write_bytes(b"not a video")
    add_video(data, 900009, "pictures/broken.mp4")
    ids.append(900009)
    (gfdb.GF_DATA / "ids").write_text("\n".join(map(str, ids)))
    cmd = [sys.executable, str(Path(vs.__file__)), "--ids", str(gfdb.GF_DATA / "ids")]
    env = os.environ | {"GF_DATA": str(gfdb.GF_DATA), "NAS_ROOT": str(gfdb.NAS_ROOT)}
    count = lambda q: data.execute(q).fetchone()[0]
    p = subprocess.Popen(cmd, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    limit = time.time() + 60
    while count("SELECT count(*) FROM p_video_scan") < 2 and time.time() < limit:
        time.sleep(0.02)
    p.send_signal(signal.SIGKILL)
    p.wait()
    before = count("SELECT count(*) FROM p_video_scan")
    assert 2 <= before < 9
    first = data.execute("SELECT media_id, scanned_at, samples FROM p_video_scan ORDER BY media_id LIMIT 1").fetchone()

    # The NAS disappears during the second run: exit code 3, and no file is blamed for it.
    real_copy, calls = media.copy_local, []

    def copy(src, dst, stall_s=60):
        calls.append(src)
        if len(calls) == 2:
            nas.rename(nas.with_name("gone"))
        return real_copy(src, dst, stall_s)
    monkeypatch.setattr(media, "copy_local", copy)
    assert vs.scan(data, vs.todo(data, ids, 9, False), 1e9) == 3 and "NAS_ROOT went away" in capsys.readouterr().out
    nas.with_name("gone").rename(nas)
    assert count("SELECT count(*) FROM p_video_scan WHERE status<>'ok'") == 0
    monkeypatch.setattr(media, "copy_local", real_copy)

    out = subprocess.run(cmd, env=env, capture_output=True, text=True)
    assert out.returncode == 0 and "'skipped: file is missing': 1" in out.stdout and "skipped: ffprobe" in out.stdout and "pictures/" not in out.stdout + out.stderr
    assert count("SELECT count(*) FROM p_video_scan WHERE status='ok'") == 7 and count("SELECT count(*) FROM p_video_scan") == 9
    assert data.execute("SELECT count(*), count(DISTINCT media_id) FROM p_video_span").fetchone() == (7, 7)
    assert data.execute("SELECT media_id, scanned_at, samples FROM p_video_scan ORDER BY media_id LIMIT 1").fetchone() == first
    assert not (gfdb.GF_DATA / "tmp-video").exists()
    assert "nothing left" in subprocess.run(cmd, env=env, capture_output=True, text=True).stdout
