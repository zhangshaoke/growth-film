import json

import numpy as np
import pytest
from PIL import Image

import facelib
import gapfill
import gfdb
import qumagie_export as qe


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(gfdb, "GF_DATA", tmp_path)
    return gapfill.open_db()


def vec(*parts):
    v = np.zeros(512, np.float32)
    for i, x in parts:
        v[i] = x
    return v / np.linalg.norm(v)


def test_load_upright_rotates_shrinks_and_drops_exif(tmp_path):
    im = Image.new("RGB", (3000, 1000), "white")
    im.paste("black", (0, 0, 1500, 1000))
    exif = Image.Exif()
    exif[0x0112] = 6
    im.save(tmp_path / "a.jpg", exif=exif)
    out = facelib.load_upright(tmp_path / "a.jpg")
    assert out.size == (683, 2048) and out.getpixel((300, 10)) < (20, 20, 20) and out.getpixel((300, 2000)) > (235, 235, 235)
    out.save(tmp_path / "b.jpg")
    assert not Image.open(tmp_path / "b.jpg").getexif()
    im.resize((90, 30)).save(tmp_path / "c.png")
    assert facelib.load_upright(tmp_path / "c.png").size == (90, 30)


def test_match_joins_groups_of_one_person_then_picks_the_nearest_group():
    ref = np.stack([vec((0, 1), (1, .3))] * 5 + [vec((0, 1), (2, .3))] * 5 + [vec((9, 1))] * 5)
    who, score, lead, near = gapfill.match(np.stack([vec((0, 1), (2, .2)), vec((9, 1))]), ref,
                                           [1] * 5 + [2] * 5 + [3] * 5, {1: "child", 2: "child", 3: "group 3"})
    assert who.tolist() == ["child", "group 3"] and near.tolist() == [2, 3]
    assert score.min() > 0.9 and lead.min() > 0.9


def test_cluster_ids_survive_a_rerun():
    assert gapfill.keep_group_ids([4, 4, 4, 7, 7, -1], [1000009, 1000009, None, None, 5, 1000001], 1000020) == {4: 1000009, 7: 1000020}


def test_twins_share_a_group(db):
    assert qe.find_twins({1: "a/IMG_1.HEIC", 2: "a/IMG_1.JPG", 3: "b/IMG_1.JPG", 4: "a/x.png"}) == [(1, 2)]
    assert qe.merge_groups([(5, 2), (5, 9), (1000002, 1), (1000002, 2)], {1, 2, 9}) == {2: 5, 9: 5, 1: 5}


def test_assign_is_idempotent_and_leaves_decisions(db):
    def face(fid, v, source, group=None):
        db.execute("INSERT INTO media (id, path, kind, taken_at, taken_src) VALUES (?,?,'photo','2022-01-01T00:00:00','filename')", (fid, f"pictures/{fid}.jpg"))
        db.execute("INSERT INTO faces (id, media_id, group_id, x, y, w, h, source) VALUES (?,?,?,.1,.1,.2,.2,?)", (fid, fid, group, source))
        if source == "local":
            db.execute("INSERT INTO p_face_emb VALUES (?,?,.9,?,?)", (fid, gapfill.MODEL, json.dumps([]), v.tobytes()))
        else:
            db.execute("INSERT INTO p_ref (face_id, model, split, status, emb) VALUES (?,?,'ref','ok',?)", (fid, gapfill.MODEL, v.tobytes()))
    for g, axis in ((7, 0), (8, 1)):
        db.execute("INSERT INTO face_groups (id, face_count, media_count) VALUES (?,0,0)", (g,))
        for i in range(5):
            face(g * 10 + i, vec((axis, 1)), "qumagie", g)
    face(1000000, vec((0, 1), (3, .2)), "local")
    for i in range(1, 6):
        face(1000000 + i, vec((5, 1), (10 + i, .1)), "local")
    face(1000006, vec((6, 1)), "local")
    db.execute("INSERT INTO group_decisions VALUES (7, 'child', 't')")
    gapfill.assign(db, None)
    got = dict(db.execute("SELECT id, group_id FROM faces WHERE source='local'"))
    assert got[1000000] == 7 and got[1000006] is None and len({got[1000000 + i] for i in range(1, 6)}) == 1 and got[1000001] >= 1000000
    db.execute("INSERT INTO group_decisions VALUES (?, 'mom', 't')", (got[1000001],))
    state = [db.execute(f"SELECT * FROM {t} ORDER BY 1").fetchall() for t in ("faces", "face_groups", "group_decisions")]
    gapfill.assign(db, None)
    assert state == [db.execute(f"SELECT * FROM {t} ORDER BY 1").fetchall() for t in ("faces", "face_groups", "group_decisions")]
    assert db.execute("SELECT face_count FROM face_groups WHERE id=7").fetchone()[0] == 6


def test_video_bench_decodes_upright_at_the_asked_rate(tmp_path):
    import subprocess
    import video_bench
    clip = tmp_path / "v.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=1920x1080:rate=30:duration=4", "-pix_fmt", "yuv420p", str(tmp_path / "a.mp4")], check=True)
    subprocess.run(["ffmpeg", "-v", "error", "-display_rotation", "90", "-i", str(tmp_path / "a.mp4"), "-c", "copy", str(clip)], check=True)
    size, duration = video_bench.probe(clip)
    assert size == (720, 1280) and abs(duration - 4) < 0.1
    got = list(video_bench.frames(clip, size, vf="fps=2,"))
    assert len(got) in (8, 9) and got[0].shape == (1280, 720, 3)
    assert len(list(video_bench.frames(clip, size, ("-skip_frame", "nokey")))) >= 1
