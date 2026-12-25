import json
from collections import Counter
from datetime import date

import numpy as np
import pytest
from PIL import Image

import events
import fetch
import gfdb
import score

SENSITIVE = """CREATE TABLE p_sensitive (media_id INTEGER PRIMARY KEY, label TEXT NOT NULL, score REAL NOT NULL,
  flagged INTEGER NOT NULL, model TEXT NOT NULL, scored_at TEXT NOT NULL)"""


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(gfdb, "GF_DATA", tmp_path)
    monkeypatch.setattr(gfdb, "NAS_ROOT", tmp_path / "nas")
    d = events.open_db()
    d.execute("INSERT INTO meta VALUES ('child_birthday', '2018-06-22')")  # made up, like every date in the tests
    d.execute(SENSITIVE)
    d.execute("CREATE TABLE p_motion (path TEXT PRIMARY KEY, bytes INTEGER)")
    d.executemany("INSERT INTO face_groups (id, face_count, media_count) VALUES (?,1,1)", [(1,), (2,), (3,)])
    d.executemany("INSERT INTO group_decisions VALUES (?,?,'t')", [(1, "child"), (2, "mom")])
    (tmp_path / "proxies").mkdir()
    return d


def still(db, mid, taken, kind="photo", dup=None, groups=(1,), path=None, proxy=False, first=0.5, size=1000):
    db.execute("INSERT INTO media (id, path, kind, live_video_path, taken_at, taken_src, width, height, bytes, dup_group, proxy_path) "
               "VALUES (?,?,?,?,?,'filename',3000,4000,?,?,?)", (mid, path or f"pictures/{mid}.jpg", kind,
               f"pictures/{mid}.mov" if kind == "live" else None, taken, size, dup, f"proxies/{mid}.jpg" if proxy else None))
    for i, g in enumerate(groups):
        db.execute("INSERT INTO faces (id, media_id, group_id, x, y, w, h, thumb_path, source) VALUES (?,?,?,.3,.3,.2,.2,'t.jpg','qumagie')", (mid * 10 + i, mid, g))
    if 1 in groups:
        db.execute("INSERT INTO p_pool VALUES (?,1,?,'alone',?)", (mid, mid * 10, first))
    if proxy:
        Image.new("RGB", (300, 400), (mid % 255, 90, 120)).save(gfdb.GF_DATA / f"proxies/{mid}.jpg")


def seen(db, mid, flagged=0, feature=None, party=0.5, faces=3):
    v = np.zeros(64, np.float32)
    v[mid % 64 if feature is None else feature] = 1
    fs = [[0.9, 0.2, 0.9, 0, 120, 200, int(i == 0)] for i in range(faces)]
    db.execute("INSERT INTO p_event_look VALUES (?,?,?,.5,?,120,?,?)", (mid, events.LOOK, party, 0.1 + mid % 7 / 100, json.dumps(fs), v.tobytes()))
    db.execute("INSERT INTO p_sensitive VALUES (?,?,.5,?,'m','t')", (mid, "bath" if flagged else "none", flagged))


def ids(db, event, table="p_event_pool"):
    return {m for m, in db.execute(f"SELECT media_id FROM {table} WHERE event=?", (event,))}


def test_window_edges(db):
    assert events.windows(date(2018, 6, 22))["B1"] == ("2019-06-19", "2019-07-08") and len(events.windows(date(2018, 6, 22))) == 4
    for i, d in enumerate(("2019-06-18T23:59:59", "2019-06-19T00:00:00", "2019-07-08T23:59:59", "2019-07-09T00:00:00"), 1):
        still(db, i, d, groups=())
    still(db, 5, "2019-06-22T10:00:00", path="pictures/5.PNG")
    still(db, 6, "2019-06-22T10:00:00", path="videos/6.jpg")
    still(db, 7, "2019-06-22T10:00:00", path="albums/7.jpg")
    events.plan(db)
    assert ids(db, "B1") == {2, 3}


def test_one_per_group_and_no_candidates(db):
    still(db, 1, "2019-06-22T10:00:00", dup=1, first=0.9)
    still(db, 2, "2019-06-22T10:00:01", dup=1, kind="live", first=0.1)
    still(db, 3, "2019-06-22T11:00:00", dup=2, first=0.1)
    still(db, 4, "2019-06-22T11:00:01", dup=2, first=0.9)
    still(db, 5, "2019-06-22T12:00:00", dup=3)
    still(db, 6, "2019-06-22T12:00:00", dup=3)   # a copy of a candidate
    still(db, 7, "2019-06-22T13:00:00")
    still(db, 8, "2019-06-22T14:00:00")
    still(db, 9, "2019-06-22T15:00:00", proxy=True)
    seen(db, 9, flagged=1)
    db.execute("INSERT INTO candidates (media_id, age_month, rank) VALUES (5, 12, 1)")
    db.executemany("INSERT INTO media_decisions VALUES (?,?,NULL,'t')", [(7, "ban"), (8, "no_ai")])
    events.plan(db)
    assert ids(db, "B1") == {2, 4}


def test_big_days_cover_the_quarters(db):
    mid = 0
    for month, day, n in [("2019-10", d, 9) for d in range(1, 6)] + [("2020-01", 1, 2), ("2020-06", 20, 30)]:
        for i in range(n):
            mid += 1
            still(db, mid, f"{month}-{day:02d}T10:{i:02d}:00")
    events.plan(db)
    days = {d for d, in db.execute("SELECT DISTINCT day FROM p_event_pool WHERE event LIKE 'D%'")}
    assert days == {"2019-10-01", "2019-10-02", "2019-10-03", "2020-01-01"}  # three per quarter, not the birthday


def test_group_and_before_pools(db):
    still(db, 1, "2019-11-01T10:00:00", groups=(1, 2, 3))
    still(db, 2, "2019-11-01T11:00:00", groups=(1, 2))
    still(db, 3, "2019-11-01T12:00:00", groups=(2, 3, 3))    # not the child
    still(db, 11, "2017-08-21T10:00:00", groups=(2,))
    still(db, 12, "2017-08-22T10:00:00", groups=(2,))
    still(db, 13, "2018-06-21T10:00:00", groups=())
    still(db, 14, "2018-06-22T10:00:00", groups=(2,))
    still(db, 15, "2019-02-01T10:00:00", groups=(2,), path="albums/15.jpg")
    still(db, 16, "2019-02-01T10:00:00", groups=(1,), path="albums/16.jpg")
    still(db, 17, "2018-02-01T10:00:00", groups=(2,))
    db.execute("INSERT INTO tags (media_id, tag, source) VALUES (17, '截屏', 'qumagie')" if "source" in [r[1] for r in db.execute("PRAGMA table_info(tags)")]
               else "INSERT INTO tags VALUES (17, '截屏')")
    events.plan(db)
    assert ids(db, "G") == {1} and ids(db, "P") == {12, 13, 15}


def test_budget_sampling_and_a_second_plan(db, monkeypatch):
    for i in range(200):
        still(db, i + 1, f"2019-06-22T{8 + i // 20:02d}:{i % 20:02d}:00", groups=(), size=10)
    monkeypatch.setattr(events, "MAX_BYTES", 500)
    events.plan(db)
    got = sorted(ids(db, "B1"))
    assert 40 <= len(got) <= 50 and got[0] < 5 and got[-1] > 195 and max(np.diff(got)) <= 6
    db.execute("UPDATE media SET proxy_path='x' WHERE id IN (SELECT media_id FROM p_event_pool)")
    events.plan(db)
    assert sorted(ids(db, "B1")) == got
    assert events.share_out({"a": 100, "b": 4, "c": 0}, 12) == {"a": 10, "b": 2, "c": 0} and events.share_out({"a": 2}, 9) == {"a": 2}


def test_caps_and_near_duplicates(db):
    for i in range(1, 121):
        still(db, i, f"2019-06-{19 + i % 8:02d}T10:{i % 60:02d}:00", groups=(), proxy=True)
        seen(db, i, feature=i % 64 if i > 4 else 0)
    still(db, 200, "2019-06-22T10:00:00", proxy=True)
    seen(db, 200, flagged=1, party=1)
    db.execute("INSERT INTO p_event_pool SELECT id, 'B1', substr(taken_at,1,10), 0 FROM media")
    events.select(db, True)
    assert db.execute("SELECT count(*) FROM p_event_pick").fetchone()[0] == 0
    events.select(db, False)
    rows = db.execute("SELECT media_id, substr(taken_at,1,10) FROM p_event_pick JOIN media ON id=media_id").fetchall()
    assert len(rows) == 40 and 200 not in {m for m, _ in rows} and max(Counter(d for _, d in rows).values()) <= 16
    same = dict(id=1, day="d", dup=None, feature=np.float32([1, 0]), rate={"D": 1})
    other = same | {"id": 2}, same | {"id": 3, "day": "e"}, same | {"id": 4, "feature": np.float32([0, 1])}
    assert [r["id"] for r in events.choose([same, *other], "D", 9, 9)] in ([1, 4, 3], [1, 3, 4])
    assert [r["id"] for r in events.choose([same, other[2]], "D", 9, 9, taken=[same])] == [4]


def test_the_birthday_itself_gets_cells():
    rows = [dict(id=i, day="own" if i < 6 else str(i // 10), dup=None, feature=np.eye(64, dtype=np.float32)[i], rate={"B": 0.1 if i < 6 else 0.9}) for i in range(60)]
    got = events.choose_birthday(rows, 20, 16, [], "own")
    assert len(got) == 20 == len({r["id"] for r in got}) and sum(r["day"] == "own" for r in got) == 4


def test_before_is_half_album():
    def rows(first, n, album, rate):
        return [dict(id=i, day=str(i), dup=None, album=album, feature=np.eye(64, dtype=np.float32)[i], rate={"P": rate}) for i in range(first, first + n)]
    count = lambda a, b: Counter(r["album"] for r in events.choose_before(rows(0, a, True, 0.9) + rows(30, b, False, 0.1), 20, 5, []))
    assert count(30, 30) == {True: 10, False: 10} and count(30, 4) == {True: 16, False: 4} and count(3, 30) == {True: 3, False: 17}


def lay_out(db):
    for i in range(1, 31):
        still(db, i, f"2019-06-22T10:{i:02d}:00", groups=(1, 2), proxy=True)
        seen(db, i)
        db.execute("INSERT INTO p_event_pick VALUES (?,?,?,1,NULL,NULL)", (i, *(("B1", i) if i <= 22 else ("D03", i - 22) if i <= 26 else ("G", i - 26))))


def test_sheets_leave_out_held_back_and_keep_the_monthly_set(db, tmp_path, monkeypatch):
    lay_out(db)
    out = tmp_path / "sheets"
    out.mkdir()
    (out / "sheet-001.jpg").write_bytes(b"monthly")
    (out / "index.tsv").write_text("monthly")
    (out / "event-099.jpg").write_bytes(b"old")
    db.execute("UPDATE p_sensitive SET flagged=1, label='bath' WHERE media_id=2")
    db.execute("INSERT INTO media_decisions VALUES (3, 'no_ai', NULL, 't')")
    db.execute("DELETE FROM p_sensitive WHERE media_id=4")
    db.execute("INSERT INTO candidates (media_id, age_month, rank) VALUES (5, 12, 1)")
    for i in range(1, 23):
        checked(db, i)
    before = db.execute("SELECT * FROM candidates").fetchall()
    real, calls = events.sheets.draw, []

    def slow(page):
        if not calls:
            db.execute("INSERT INTO media_decisions VALUES (24, 'ban', NULL, 't')")  # while drawing
        calls.append(1)
        return real(page)

    monkeypatch.setattr(events.sheets, "draw", slow)
    events.build(db)
    head, *lines = (out / "event-index.tsv").read_text().splitlines()
    rows = [line.split("\t") for line in lines]
    assert head.split("\t") == ["sheet", "cell", "media_id", "kind", "orientation", "family", "face_share", "event", "date"]
    assert {int(r[2]) for r in rows} == set(range(1, 31)) - {2, 3, 4, 5, 24}
    assert rows[0] == ["event-001.jpg", "B1-01", "1", "photo", "portrait", "yes", "0.0400", "birthday-1", "2019-06-22"]
    assert {(r[0], r[7]) for r in rows} == {("event-001.jpg", "birthday-1"), ("event-002.jpg", "birthday-1"), ("event-003.jpg", "bigday"), ("event-004.jpg", "group")}
    assert sorted(p.name for p in out.iterdir()) == ["event-001.jpg", "event-002.jpg", "event-003.jpg", "event-004.jpg", "event-index.tsv", "index.tsv", "sheet-001.jpg"]
    assert (out / "sheet-001.jpg").read_bytes() == b"monthly" and (out / "index.tsv").read_text() == "monthly"
    assert db.execute("SELECT * FROM candidates").fetchall() == before
    page = Image.open(out / "event-001.jpg")
    assert page.size == (2000, 1728) and not page.getexif()


def test_fetch_and_motion(db, tmp_path):
    nas = tmp_path / "nas/pictures"
    nas.mkdir(parents=True)
    for i in (1, 2):
        still(db, i, f"2019-06-22T1{i}:00:00", kind="live")
        Image.new("RGB", (400, 300)).save(nas / f"{i}.jpg")
    (nas / "1.mov").write_bytes(b"12345")
    events.plan(db)
    assert events.fetch_pools(db, True) == 0 and all((tmp_path / f"proxies/{i}.jpg").is_file() for i in (1, 2))
    db.executemany("INSERT INTO p_event_pick VALUES (?,'B1',?,1,NULL,NULL)", [(1, 1), (2, 2)])
    for i in (1, 2):
        seen(db, i)
        checked(db, i)
    assert events.motion(db) == 1  # 2.mov is missing there
    assert (tmp_path / "live-ids-events.txt").read_text() == "1\n" and (tmp_path / "motion/1.mov").read_bytes() == b"12345"


def checked(db, mid, chars=0, digits=0, doc=0.0, scene=1.0, blur=0.0):
    db.execute("INSERT OR REPLACE INTO p_event_check VALUES (?,?,?,?,?,?,?)", (mid, events.CHECK, chars, digits, doc, scene, blur))


def test_faults_are_strict():
    f = lambda **k: events.faults(**(dict(chars=0, digits=0, doc=0, scene=1, blur=0, person=False, birthday=True) | k))
    assert f() is None and f(chars=13, digits=4) is None  # a short greeting on a cake
    assert f(chars=15) == f(digits=6) == f(doc=0.1) == f(chars=99, person=True, birthday=False) == "document"
    assert f(blur=0.6, person=True) == "blurred" and f(scene=0.2) == "empty scene" and f(scene=0.2, person=True) is None
    assert f(scene=0.2, blur=0.9, birthday=False) is None


def test_a_failing_cell_goes_blank_and_the_rest_stays(db, tmp_path):
    lay_out(db)
    for i in range(1, 23):
        checked(db, i)
    events.build(db)
    out = tmp_path / "sheets"
    old = {p.name: p.read_bytes() for p in out.iterdir()}
    index = old["event-index.tsv"].decode().splitlines()
    checked(db, 2, chars=200)
    db.execute("DELETE FROM p_event_check WHERE media_id=3")  # never checked counts as failed
    with pytest.raises(SystemExit):
        events.build(db, {2})  # page 1 would go on showing them
    assert {p.name: p.read_bytes() for p in out.iterdir()} == old
    events.build(db, {1})
    new = {p.name: p.read_bytes() for p in out.iterdir()}
    assert new.keys() == old.keys() and [n for n in new if new[n] != old[n]] and {n for n in new if new[n] != old[n]} == {"event-001.jpg", "event-index.tsv"}
    assert new["event-index.tsv"].decode().splitlines() == [r for r in index if r.split("\t")[2] not in ("2", "3")]
    a, b = (np.asarray(Image.open(__import__("io").BytesIO(x["event-001.jpg"]))).astype(int) for x in (old, new))
    cell = lambda im, n: im[:400, n * 400:(n + 1) * 400]
    assert cell(b, 1).min() > 245 and cell(b, 2).min() > 245 and cell(a, 1).min() < 200
    assert abs(cell(a, 0) - cell(b, 0)).max() < 12 and abs(cell(a, 3) - cell(b, 3)).max() < 12
    assert abs(a[402:430, 400:800] - b[402:430, 400:800]).max() < 12 and b[402:430, 400:800].min() < 80  # the label stays


@pytest.mark.skipif(not __import__("shutil").which("swiftc"), reason="needs the Swift compiler of macOS")
def test_text_counts_on_made_up_documents(tmp_path):
    font = events.sheets.ImageFont.load_default(44)
    page, card, plain = (Image.new("RGB", (1500, 2000), c) for c in ("#806040", "#806040", "#9080a0"))
    pen = events.sheets.ImageDraw.Draw(page)
    pen.rectangle((200, 200, 1300, 1800), "white")
    for y in range(20):
        pen.text((260, 260 + 70 * y), "SAMPLE FORM made up line of text", "black", font)
    pen = events.sheets.ImageDraw.Draw(card)
    pen.rectangle((400, 800, 1100, 1240), "#dfe9f2")
    pen.text((450, 1120), "110000 1990 0101 0000", "black", font)
    items = []
    for i, im in enumerate((page, card, plain), 1):
        im.save(tmp_path / f"{i}.jpg")
        items.append((i, tmp_path / f"{i}.jpg"))
    got = events.text_counts(items)
    why = {i: events.faults(*got[i], 0, 1, 0, False, True) for i in got}
    assert why == {1: "document", 2: "document", 3: None}
