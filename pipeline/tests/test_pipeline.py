import os
import re
import sqlite3
from pathlib import Path

import pytest

import bulkdir
import gfdb
import qumagie_export as qe
import scan

CONTRACT = Path(__file__).parents[2] / "docs/contracts.md"


def layout(db):
    names = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'p\\_%' ESCAPE '\\'")]
    return {t: db.execute(f"PRAGMA table_info({t})").fetchall() for t in names}


def contract_layout():
    ref = sqlite3.connect(":memory:")
    ref.executescript(re.search(r"```sql\n(.*?)```", CONTRACT.read_text(), re.S).group(1))
    return layout(ref)


@pytest.fixture
def db(tmp_path):
    return gfdb.connect(tmp_path / "index.db")


def test_schema_matches_contract(db):
    assert layout(db) == contract_layout()
    assert db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"


@pytest.mark.skipif(not (gfdb.GF_DATA / "index.db").exists(), reason="no real index.db")
def test_real_index_matches_contract():
    real = sqlite3.connect(f"file:{gfdb.GF_DATA}/index.db?mode=ro", uri=True)
    assert layout(real) == contract_layout()
    assert real.execute("PRAGMA journal_mode").fetchone()[0] == "wal"


@pytest.mark.parametrize("name, want", [
    ("2019-05-01 10.20.30.JPG", "2019-05-01T10:20:30"),
    ("2019-05-01 10.20.30-编辑(1).jpg", "2019-05-01T10:20:30"),
    ("2019-05-01 10.20.30_2.jpg", "2019-05-01T10:20:30"),
    ("ScreenRecording_05-21-2020 08-09-10_1.mp4", "2020-05-21T08:09:10"),
    ("2019-13-01 10.20.30.jpg", None), ("IMG_0001.HEIC", None), ("12.JPG", None)])
def test_taken_from_name(name, want):
    assert scan.taken_from_name(name) == want


def test_walk_skips_and_reads_sizes(tmp_path):
    for rel in ("pictures/2019/05/a.jpg", "pictures/@Recycle/b.jpg", "pictures/.@__thumb/c.jpg",
                "pictures/@Recently-Snapshot/d.jpg", "pictures/.DS_Store"):
        f = tmp_path / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(b"x" * 7)
    os.utime(tmp_path / "pictures/2019/05/a.jpg", (1000, 1000))
    assert scan.walk(tmp_path, ("pictures",)) == [("pictures/2019/05/a.jpg", 7, 1000)]
    with pytest.raises(OSError):
        scan.walk(tmp_path, ("absent",))


def test_bulk_listing_spans_buffers(tmp_path):
    for i in range(4000):
        (tmp_path / f"{i:04d}-{'n' * 80}").write_bytes(b"z" * (i % 5))
    got = {e.name: e.size for e in bulkdir.list_folder(tmp_path)}
    assert got == {e.name: e.stat().st_size for e in os.scandir(tmp_path)}


FILES = [("pictures/2019/05/IMG_1.HEIC", 1, 0), ("pictures/2019/05/IMG_1.JPG", 1, 0),
         ("pictures/2019/05/IMG_1.MOV", 1, 0), ("pictures/2019/05/2019-05-02 01.02.03.heic", 1, 0),
         ("pictures/2019/05/2019-05-02 01.02.03.mov", 1, 0), ("pictures/2019/06/IMG_1.MOV", 1, 0),
         ("pictures/2019/05/shot.png", 1, 0), ("pictures/2019/05/shot.mov", 1, 0)]


def test_live_pairing():
    rows, stats = scan.build_rows(FILES)
    kinds = {r["path"].removeprefix("pictures/2019/"): (r["kind"], r["live"]) for r in rows}
    assert kinds == {
        "05/IMG_1.HEIC": ("photo", None), "05/IMG_1.JPG": ("live", "pictures/2019/05/IMG_1.MOV"),
        "05/2019-05-02 01.02.03.heic": ("live", "pictures/2019/05/2019-05-02 01.02.03.mov"),
        "06/IMG_1.MOV": ("video", None), "05/shot.png": ("photo", None), "05/shot.mov": ("video", None)}
    assert stats["paired .mov"] == 2


def source():
    p = "Multimedia/pictures/2019/05/"
    return dict(
        pictures=[[1, p + "IMG_1.JPG", 100, 200, 6, 1556704800, 1], [2, p + "2019-05-02 01.02.03.heic", 400, 300, 6, 5, 16],
                  [3, p + "gone.jpg", 10, 10, 1, 5, 1]],
        videos=[[1, p + "IMG_1.MOV", 10, 20, 3, 5, 77], [2, "Multimedia/pictures/2019/06/IMG_1.MOV", 10, 20, 9, 1556704800, 88]],
        faces=[[11, 1, 1, 10, 20, 50, 100, 7], [12, 1, 2, 0, 0, 4, 3, 7], [13, 1, 3, 1, 1, 1, 1, 8]],
        clusters=[[7, 11], [8, 13]], tags=[[1, "蛋糕", 10000], [1, "蛋糕", 9000], [3, "x", 1], [99, "x", 1]],
        similar=[[5, 1], [5, 2], [6, 3]])


def test_export_and_rerun(db):
    rows, _ = scan.build_rows(FILES)
    scan.store(db, rows)
    stats = qe.export(db, source(), {11, 12, 13})
    assert stats["faces dropped, file missing"] == 1 and stats["groups dropped, no face left"] == 1
    assert stats["tags dropped, file missing"] == 1
    assert stats["tags dropped, orphan of a deleted QuMagie picture"] == 1
    jpg = db.execute("SELECT id, qumagie_id, width, height, duration_s, taken_at, taken_src, dup_group "
                     "FROM media WHERE path LIKE '%05/IMG_1.JPG'").fetchone()
    assert jpg[1:] == (1, 100, 200, 3, "2019-05-01T10:00:00", "qumagie", 5)
    assert db.execute("SELECT width, height, taken_src FROM media WHERE path LIKE '%.heic' AND path LIKE '%2019-05-02%'"
                      ).fetchone() == (300, 400, "filename")
    assert db.execute("SELECT x, y, w, h FROM faces WHERE id=11").fetchone() == (0.1, 0.1, 0.5, 0.5)
    assert db.execute("SELECT * FROM face_groups").fetchall() == [
        (7, None, 2, 2, "2019-05-01T10:00:00", "2019-05-02T01:02:03", 11)]

    assert db.execute("SELECT * FROM p_motion").fetchall() == [("pictures/2019/05/IMG_1.MOV", 77)]
    db.execute("INSERT INTO group_decisions VALUES (7, 'child', 't')")
    db.execute("INSERT INTO media_decisions VALUES (?, 'star', 'n', 't')", (jpg[0],))
    db.execute("INSERT INTO faces (id, media_id, group_id, source) VALUES (9000001, ?, 7, 'local')", (jpg[0],))
    tables = ("media", "faces", "tags", "group_decisions", "media_decisions")
    before = {t: db.execute(f"SELECT * FROM {t} ORDER BY 1").fetchall() for t in tables}
    scan.store(db, scan.build_rows(FILES)[0])
    qe.export(db, source(), {11, 12, 13})
    assert before == {t: db.execute(f"SELECT * FROM {t} ORDER BY 1").fetchall() for t in tables}
    assert db.execute("SELECT face_count, media_count FROM face_groups").fetchone() == (3, 2)


def test_store_removes_vanished_media_but_keeps_decided(db):
    rows, _ = scan.build_rows([(f"pictures/{i}.jpg", 1, 0) for i in range(30)])
    scan.store(db, rows)
    db.execute("INSERT INTO media_decisions SELECT id, 'ban', NULL, 't' FROM media WHERE path='pictures/0.jpg'")
    stats = scan.store(db, rows[2:])
    assert (stats["removed"], stats["missing but kept (owner decision)"], stats["after"]) == (1, 1, 29)
    with pytest.raises(SystemExit):
        scan.store(db, rows[:5])


def test_overlapping_similar_groups_merge():
    assert qe.merge_groups([(5, 1), (5, 2), (3, 2), (3, 4), (9, 7)], {1, 2, 4, 7}) == {1: 3, 2: 3, 4: 3}
