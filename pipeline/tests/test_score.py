import json
from datetime import date, timedelta

import numpy as np
import pytest
from PIL import Image

import facelib
import fetch
import gfdb
import score
import sheets


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(gfdb, "GF_DATA", tmp_path)
    monkeypatch.setattr(gfdb, "NAS_ROOT", tmp_path / "nas")
    d = score.open_db()
    d.execute("INSERT INTO meta VALUES ('child_birthday', '2018-06-22')")  # made up, like every date in the tests
    d.execute(fetch.PRIVATE)
    d.execute("CREATE TABLE p_motion (path TEXT PRIMARY KEY, bytes INTEGER)")
    d.execute("CREATE TABLE p_face_emb (face_id INTEGER, model TEXT, det_score REAL, marks TEXT, emb BLOB)")
    d.executemany("INSERT INTO face_groups (id, face_count, media_count) VALUES (?,1,1)", [(1,), (2,), (3,)])
    d.executemany("INSERT INTO group_decisions VALUES (?,?,'t')", [(1, "child"), (2, "mom")])
    return d


def still(db, mid, taken, kind="photo", dup=None, groups=(1,), q=1.0, proxy=None):
    db.execute("INSERT INTO media (id, path, kind, live_video_path, taken_at, taken_src, width, height, bytes, dup_group, proxy_path) "
               "VALUES (?,?,?,?,?,'filename',3000,4000,1000000,?,?)",
               (mid, f"pictures/{mid}.jpg", kind, f"pictures/{mid}.mov" if kind == "live" else None, taken, dup, proxy))
    for i, g in enumerate(groups):
        db.execute("INSERT INTO faces (id, media_id, group_id, x, y, w, h, thumb_path, source) VALUES (?,?,?,.3,.3,.2,.2,'t.jpg','qumagie')", (mid * 10 + i, mid, g))
        for view in ("thumb", "proxy"):
            db.execute("INSERT INTO p_face_look VALUES (?,?,?,1,.9,?,.9,0,120,'[[0.4,0.4],[0.6,0.4]]')", (mid * 10 + i, view, score.SCORER, q))


MONTHS = ("2018-11", "2018-12", "2019-01", "2019-02", "2019-03")


def test_age_month_counts_whole_months():
    b = date(2018, 6, 22)
    assert [score.age_month(d, b) for d in ("2018-06-22", "2018-07-21T23:00:00", "2018-07-22", "2019-06-21", "2019-06-22", "2018-06-21")] == [0, 0, 1, 11, 12, -1]


def test_birthday_comes_from_meta_and_moves_the_months(db):
    still(db, 1, "2018-07-25T10:00:00")
    still(db, 2, "2018-06-23T10:00:00")
    score.first(db)
    assert dict(db.execute("SELECT media_id, age_month FROM p_shortlist")) == {1: 1, 2: 0}
    db.execute("UPDATE meta SET value='2018-06-24' WHERE key='child_birthday'")
    score.open_db().close()
    score.first(db)
    assert dict(db.execute("SELECT media_id, age_month FROM p_shortlist")) == {1: 1}
    db.execute("UPDATE meta SET value='2018-05-22' WHERE key='child_birthday'")
    score.first(db)
    assert dict(db.execute("SELECT media_id, age_month FROM p_shortlist")) == {1: 2, 2: 1}
    db.execute("DELETE FROM meta WHERE key='child_birthday'")
    with pytest.raises(SystemExit):
        score.first(db)


def test_shortlist_rules(db):
    start = date(2018, 10, 22)
    mid = 0
    for day in range(20):
        for n in range(8):
            mid += 1
            still(db, mid, f"{start + timedelta(day)}T10:{n // 3:02d}:{n:02d}", kind="live" if n == 7 else "photo",
                  dup=day * 10 if n in (0, 5) else None, groups=(1, 2) if n == 6 else (1,), q=0.1 + n * -0.01)
    still(db, 900, "2018-10-25T12:00:00", dup=5000)
    still(db, 901, "2018-10-25T13:00:00", dup=5000)     # same shot as the banned one
    still(db, 902, "2018-10-26T12:00:00", groups=(3,))  # starred, no child face
    still(db, 903, "2018-10-26T12:00:00", groups=(2,))  # not the child
    db.executemany("INSERT INTO media_decisions VALUES (?,?,NULL,'t')", [(900, "ban"), (902, "star")])
    score.first(db)
    rows = db.execute("SELECT m.id, m.taken_at, m.kind, m.dup_group, p.company FROM p_shortlist s JOIN media m ON m.id=s.media_id JOIN p_pool p USING (media_id)").fetchall()
    ids = {r[0] for r in rows}
    assert len(rows) == 40 and 902 in ids and not ids & {900, 901, 903}
    dups = [r[3] for r in rows if r[3]]
    assert len(dups) == len(set(dups))
    for cut, cap in ((10, 6), (16, 2)):
        assert max(sum(r[1][:cut] == s[1][:cut] for r in rows) for s in rows) <= cap
    assert sum(r[2] == "live" for r in rows) >= 10 and sum("mom" in r[4] for r in rows) >= 8
    before = db.execute("SELECT * FROM p_shortlist ORDER BY 1").fetchall()
    score.first(db)
    assert before == db.execute("SELECT * FROM p_shortlist ORDER BY 1").fetchall()


def test_a_copy_with_a_later_date_is_not_a_second_pick(db):
    still(db, 1, "2018-11-01T10:00:00", dup=9, q=0.1)
    still(db, 2, "2019-03-01T10:00:00", dup=9, q=0.5)
    score.first(db)
    assert db.execute("SELECT media_id FROM p_shortlist").fetchall() == [(1,)]
    assert db.execute("SELECT count(*) FROM p_lapse").fetchone()[0] <= 1


def test_look_prefers_sharp_and_frontal():
    rng = np.random.default_rng(1)
    im = np.repeat(np.repeat(rng.integers(60, 200, (60, 60, 3), np.uint8), 5, 0), 5, 1)
    marks = np.float32([[100, 120], [200, 120], [150, 170], [110, 220], [190, 220]])
    side = np.float32([[100, 120], [200, 120], [195, 170], [160, 220], [210, 220]])
    a = score.look(im, facelib.Face((80, 80, 140, 180), 0.9, marks))
    blurred = score.cv2.GaussianBlur(im, (0, 0), 6)
    assert a[1] > 2 * score.look(blurred, facelib.Face((80, 80, 140, 180), 0.9, marks))[1]
    assert a[2] > 0.95 and score.look(im, facelib.Face((80, 80, 140, 180), 0.9, side))[2] < 0.2 and a[3] == 0


def placeholder(tmp_path, mid):
    (tmp_path / "proxies").mkdir(exist_ok=True)
    exif = Image.Exif()
    exif[0x8825] = {1: "N"}
    Image.new("RGB", (400, 300), (mid * 7 % 255, 90, 120)).save(tmp_path / f"proxies/{mid}.jpg", exif=exif)
    return f"proxies/{mid}.jpg"


def test_refine_select_and_sheets(db, tmp_path):
    for i in range(1, 41):
        still(db, i, f"{MONTHS[i % 4]}-{1 + i % 20:02d}T10:{i:02d}:00", q=0.05 + i / 100, proxy=placeholder(tmp_path, i), dup=i // 2 + 100 if i < 5 else None)
    db.execute("INSERT INTO p_lapse VALUES (7, 6, 1, 70, NULL, 'pending')")
    score.refine(db)
    assert db.execute("SELECT count(*), count(smile) FROM scores").fetchone() == (40, 0)
    assert db.execute("SELECT eyes, status FROM p_lapse").fetchone() == ("[[0.4,0.4],[0.6,0.4]]", "ready")
    score.select(db, True)
    assert db.execute("SELECT count(*) FROM candidates").fetchone()[0] == 0
    with pytest.raises(SystemExit):
        sheets.build(db)
    score.select(db, False)
    picked = {m for m, in db.execute("SELECT media_id FROM candidates")}
    assert len(picked) > 31 and not {2, 3} <= picked
    blocked = sorted(picked - {2, 3})[-1]
    twin = next(iter(picked & {2, 3}))
    db.executemany("INSERT INTO media_decisions VALUES (?,?,NULL,'t')", [(blocked, "no_ai"), (5 - twin, "no_ai")])
    names = sheets.build(db)
    shown = {m for m, in db.execute("SELECT media_id FROM candidates WHERE sheet IS NOT NULL")}
    assert shown == picked - {blocked, twin} and names == ["sheet-001.jpg", "sheet-002.jpg"]
    page = Image.open(tmp_path / "sheets/sheet-001.jpg")
    assert page.size == (2000, 1728) and not page.getexif() and not {"icc_profile", "comment", "exif", "xmp"} & page.info.keys()
    assert all(c[0] == f"{c[1]:02d}-{c[2]:02d}" for c in db.execute("SELECT sheet_cell, age_month, rank FROM candidates WHERE sheet IS NOT NULL"))


def test_fetch_resumes_and_stops_without_the_nas(db, tmp_path):
    still(db, 1, "2018-11-01T10:00:00", kind="live")
    still(db, 2, "2018-11-02T10:00:00")
    db.execute("INSERT INTO p_motion VALUES ('pictures/1.mov', 5)")
    score.first(db)
    assert len(fetch.plan(db)) == 3
    assert fetch.run(db) == 2 and not (tmp_path / "proxies").exists()
    nas = tmp_path / "nas/pictures"
    nas.mkdir(parents=True)
    Image.new("RGB", (4000, 3000)).save(nas / "1.jpg")
    (nas / "1.mov").write_bytes(b"12345")
    assert fetch.run(db, 1) == 0  # one still and one motion file
    assert sorted(f.name for d in ("proxies", "motion") for f in (tmp_path / d).iterdir()) == ["1.jpg", "1.mov"]
    assert fetch.run(db) == 1  # 2.jpg is missing there
    assert Image.open(tmp_path / "proxies/1.jpg").size == (2048, 1536) and (tmp_path / "motion/1.mov").read_bytes() == b"12345"
    assert not list(tmp_path.glob("*/.*.part"))
    Image.new("RGB", (400, 300)).save(nas / "2.jpg")
    assert fetch.run(db) == 0
    assert dict(db.execute("SELECT id, proxy_path FROM media")) == {1: "proxies/1.jpg", 2: "proxies/2.jpg"}
    assert fetch.plan(db) == []


SENSITIVE = """CREATE TABLE p_sensitive (media_id INTEGER PRIMARY KEY, label TEXT NOT NULL, score REAL NOT NULL,
  flagged INTEGER NOT NULL, model TEXT NOT NULL, scored_at TEXT NOT NULL)"""


def looked(db, **labels):
    db.executemany("INSERT INTO p_sensitive VALUES (?,?,.5,?,'m','t')", [(int(k[1:]), v, int(v != "none")) for k, v in labels.items()])


def test_held_back_follows_the_contract(db):
    for i in range(1, 11):
        still(db, i, f"2018-11-{i:02d}T10:00:00", dup={7: 50, 8: 50, 9: 60, 10: 60}.get(i))
    db.executemany("INSERT INTO media_decisions VALUES (?,?,NULL,'t')",
                   [(3, "star"), (4, "star"), (5, "star"), (5, "ban"), (6, "no_ai"), (9, "ban")])
    owner = {5: ("ban", "owner"), 6: ("no_ai", "owner"), 9: ("ban", "owner"), 10: ("ban", "owner")}
    assert score.held_back(db) == owner  # table absent: only the owner's marks count
    db.execute(SENSITIVE)
    looked(db, m1="none", m2="bath", m3="unclothed", m5="none", m6="none", m7="medical", m8="none", m9="none", m10="none")
    # 3 is flagged and 4 has no row, but both have a star; 8 is a copy of 7
    assert score.held_back(db) == owner | {2: ("flagged", "bath"), 7: ("flagged", "medical"), 8: ("copy of a flagged still", "medical")}
    db.execute("DELETE FROM p_sensitive WHERE media_id=1")
    assert score.held_back(db)[1] == ("not looked at", "")


def test_a_held_back_still_frees_its_place(db, tmp_path):
    for i in range(1, 21):
        still(db, i, f"2018-11-{i:02d}T10:00:00", q=1 - i / 100, proxy=placeholder(tmp_path, i))
    db.execute("INSERT INTO clips (id, media_id, start_s, end_s) VALUES (1, 1, 0, 2)")
    db.execute("INSERT INTO candidates (media_id, clip_id, age_month, rank) VALUES (1, 1, 4, 1)")
    score.select(db, False)
    stills = "SELECT media_id FROM candidates WHERE clip_id IS NULL"
    first = {m for m, in db.execute(stills)}
    db.execute(SENSITIVE)
    looked(db, **{f"m{i}": "bath" if i in (1, 2) else "none" for i in range(1, 21)})
    sheets.build(db)
    assert {m for m, in db.execute(stills + " AND sheet IS NOT NULL")} == first - {1, 2}
    before = {m for m, in db.execute("SELECT id FROM media WHERE taken_at < '2018-11-22'")}
    score.select(db, False)
    second = {m for m, in db.execute(stills)}
    assert {1, 2} <= first and not {1, 2} & second
    month = lambda ids: sum(db.execute("SELECT taken_at < '2018-11-22' FROM media WHERE id=?", (i,)).fetchone()[0] for i in ids)
    assert before and month(second) == min(16, 18) == month(first)
    assert db.execute("SELECT count(*) FROM candidates WHERE clip_id=1").fetchone()[0] == 1


@pytest.mark.parametrize("ban", [False, True])
@pytest.mark.parametrize("no_ai", [False, True])
@pytest.mark.parametrize("clear", [(), ("star",), ("ok",), ("star", "ok")])
@pytest.mark.parametrize("state", ["clean", "flagged", "unscored"])
def test_every_combination_of_decision_and_flag(db, state, clear, no_ai, ban):
    still(db, 1, "2018-11-01T10:00:00")
    db.execute(SENSITIVE)
    if state != "unscored":
        looked(db, m1="bath" if state == "flagged" else "none")
    marks = [*clear, *["no_ai"] * no_ai, *["ban"] * ban]
    db.executemany("INSERT INTO media_decisions VALUES (1,?,NULL,'t')", [(m,) for m in marks])
    if ban or no_ai:
        want = {1: ("ban" if ban else "no_ai", "owner")}
    elif clear or state == "clean":
        want = {}
    else:
        want = {1: ("flagged", "bath") if state == "flagged" else ("not looked at", "")}
    assert score.held_back(db) == want


def test_ok_on_copies_and_twins(db):
    for i, dup in ((1, 50), (2, 50), (3, 60), (4, 60), (5, 70), (6, 70), (7, None), (8, None)):
        still(db, i, f"2018-11-{i:02d}T10:00:00", dup=dup)
    db.execute("UPDATE media SET path='pictures/A.HEIC' WHERE id=7")
    db.execute("UPDATE media SET path='pictures/a.jpg' WHERE id=8")
    db.execute(SENSITIVE)
    looked(db, m1="bath", m2="none", m3="bath", m4="none", m5="bath", m6="bath", m7="none", m8="none")
    db.executemany("INSERT INTO media_decisions VALUES (?,?,NULL,'t')", [(1, "ok"), (4, "ok"), (5, "ok"), (7, "no_ai"), (8, "ok")])
    # 1 cleared, so its copy 2 is free; 4 cleared but 3 is still flagged; 6 has a flag of its own; 8 is the twin of a no_ai still
    assert score.held_back(db) == {3: ("flagged", "bath"), 6: ("flagged", "bath"), 7: ("no_ai", "owner"), 8: ("no_ai", "owner")}


def test_ok_makes_selectable_but_does_not_force(db, tmp_path):
    for i in range(1, 6):
        still(db, i, f"2018-11-{i:02d}T10:00:00", q=0.5, proxy=placeholder(tmp_path, i))
    still(db, 6, "2018-11-06T10:00:00")  # the letter-case twin: shortlisted, no proxy, no row
    db.executemany("UPDATE p_face_look SET found=0 WHERE face_id=?", [(30,), (40,)])
    db.execute(SENSITIVE)
    looked(db, m1="bath", m2="bath", m3="bath", m4="bath", m5="none")
    db.executemany("INSERT INTO media_decisions VALUES (?,?,NULL,'t')", [(1, "ok"), (3, "ok"), (4, "star"), (6, "ok")])
    db.execute("INSERT INTO p_shortlist VALUES (6, 4, 1, 1, 'best')")
    score.select(db, False)
    # 3 and 4 have no usable face: the star forces 4 in, the ok does not force 3
    assert {m for m, in db.execute("SELECT media_id FROM candidates")} == {1, 4, 5}


def test_lapse_replaces_held_back_picks(db, tmp_path, capsys):
    for i in range(1, 8):  # month 4, best first
        still(db, i, f"2018-11-{i:02d}T10:00:00", q=0.9, proxy=placeholder(tmp_path, i) if i != 4 else None)
    for i, d in ((11, 1), (12, 2)):  # month 5
        still(db, i, f"2018-12-{d:02d}T10:00:00", q=0.9, proxy=placeholder(tmp_path, i))
    still(db, 21, "2019-01-01T10:00:00", q=0.9, proxy=placeholder(tmp_path, 21))  # month 6
    for i in (31, 32, 33):  # month 3, blurred; they give sharpness a range
        still(db, i, f"2018-10-0{i - 30}T10:00:00", q=0.1)
    score.first(db)
    score.refine(db)
    picks = lambda: db.execute("SELECT age_month, rank, media_id, status FROM p_lapse WHERE age_month>3 ORDER BY 1, 2").fetchall()
    start = [(4, 1, 1, "ready"), (4, 2, 2, "ready"), (4, 3, 3, "ready"), (5, 1, 11, "ready"), (5, 2, 12, "ready"), (6, 1, 21, "ready")]
    assert picks() == start
    score.lapse(db, False)
    assert picks() == start
    db.execute("UPDATE p_face_look SET eyes=NULL, found=0 WHERE face_id=50 AND view='proxy'")
    db.execute(SENSITIVE)
    looked(db, m1="none", m2="bath", m3="none", m4="none", m5="none", m6="none", m7="none", m11="medical", m12="none", m21="bath", m31="none")
    capsys.readouterr()
    score.lapse(db, True)
    assert picks() == start
    score.lapse(db, False)
    # 4 has no proxy and 5 no eye points, so 6 takes the place of 2
    changed = [(4, 1, 1, "ready"), (4, 2, 3, "ready"), (4, 3, 6, "ready"), (5, 1, 12, "ready")]
    assert picks() == changed and "months with no pick: 3, 6\n" in capsys.readouterr().out
    score.lapse(db, False)
    assert picks() == changed
    db.execute("INSERT INTO media_decisions VALUES (21, 'ok', NULL, 't')")
    db.execute("INSERT INTO media_decisions VALUES (1, 'no_ai', NULL, 't')")
    score.lapse(db, False)
    assert [p[2] for p in picks()] == [3, 6, 7, 12, 21]


def sheet_db(db, tmp_path, n=25):
    for i in range(1, n + 1):
        still(db, i, f"{MONTHS[i % 5]}-{i:02d}T10:00:00", q=0.5, proxy=placeholder(tmp_path, i))
    score.select(db, False)
    return db.execute("SELECT media_id FROM candidates ORDER BY age_month, rank").fetchall()


def test_sheets_show_only_a_label_and_follow_the_months(db, tmp_path, monkeypatch):
    order = [m for m, in sheet_db(db, tmp_path)]
    said, real = [], sheets.ImageDraw.Draw

    def spy(im):
        pen = real(im)
        write = pen.text
        pen.text = lambda xy, text, *a, **k: (said.append(text), write(xy, text, *a, **k))
        return pen

    monkeypatch.setattr(sheets.ImageDraw, "Draw", spy)
    assert sheets.build(db) == ["sheet-001.jpg", "sheet-002.jpg"]
    rows = db.execute("SELECT sheet_cell, media_id FROM candidates ORDER BY sheet, age_month, rank").fetchall()
    assert said == [c for c, _ in rows] and [m for _, m in rows] == order and len(set(said)) == 25
    assert all(len(t) == 5 and t[2] == "-" for t in said)
    for f in (tmp_path / "sheets").iterdir():
        assert max(Image.open(f).size) <= 2000 and b"Exif" not in f.read_bytes()


def test_a_decision_made_while_drawing_counts(db, tmp_path, monkeypatch):
    sheet_db(db, tmp_path)
    real, calls = sheets.draw, []

    def slow(page):
        if not calls:
            db.execute("INSERT INTO media_decisions VALUES (7, 'no_ai', NULL, 't')")
        calls.append([it["id"] for it in page])
        return real(page)

    monkeypatch.setattr(sheets, "draw", slow)
    names = sheets.build(db)
    assert 7 in sum(calls[:2], []) and 7 not in sum(calls[2:], []) and len(calls) == 4
    assert db.execute("SELECT media_id FROM candidates WHERE sheet IS NULL").fetchall() == [(7,)]
    assert sorted(f.name for f in (tmp_path / "sheets").iterdir()) == names


def test_old_sheets_go_when_everything_is_blocked(db, tmp_path):
    ids = sheet_db(db, tmp_path, 5)
    sheets.build(db)
    db.executemany("INSERT INTO media_decisions VALUES (?,'ban',NULL,'t')", ids)
    with pytest.raises(SystemExit):
        sheets.build(db)
    assert not list((tmp_path / "sheets").iterdir())
    assert db.execute("SELECT count(*) FROM candidates WHERE sheet IS NOT NULL").fetchone()[0] == 0


def test_index_lists_every_cell(db, tmp_path):
    sheet_db(db, tmp_path, 5)
    db.execute("INSERT INTO faces (id, media_id, group_id, x, y, w, h, thumb_path, source) VALUES (999,1,2,.6,.3,.2,.2,'t.jpg','qumagie')")
    Image.new("RGB", (300, 400)).save(tmp_path / "proxies/2.jpg")
    Image.new("RGB", (300, 300)).save(tmp_path / "proxies/3.jpg")
    sheets.build(db)
    assert sheets.write_index(db) == 5
    head, *lines = (tmp_path / "sheets/index.tsv").read_text().splitlines()
    rows = {int(c[2]): c for c in (line.split("\t") for line in lines)}
    assert len(head.split("\t")) == 7 and rows[1][3:] == ["photo", "landscape", "yes", "0.0400"]
    assert [rows[i][4] for i in (2, 3)] == ["portrait", "square"] and rows[2][5] == "no"
    assert {(c[0], c[1], i) for i, c in rows.items()} == set(db.execute("SELECT sheet, sheet_cell, media_id FROM candidates"))
    sheets.clear(db)
    assert not list((tmp_path / "sheets").iterdir())
