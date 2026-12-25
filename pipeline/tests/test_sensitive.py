import subprocess
import sys

import pytest

import gfdb
import score
import sensitive


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(gfdb, "GF_DATA", tmp_path)
    (tmp_path / "proxies").mkdir()
    d = gfdb.connect()
    d.execute("CREATE TABLE p_shortlist (media_id INTEGER PRIMARY KEY, age_month INTEGER NOT NULL, rank INTEGER NOT NULL, score REAL, why TEXT NOT NULL)")
    for i in range(1, 11):
        d.execute("INSERT INTO media (id, path, kind, taken_at, taken_src) VALUES (?,?,?,'2018-10-01','filename')",
                  (i, f"{i}.jpg", "video" if i == 10 else "photo"))
    return d


def shortlist(db, *ids):
    db.executemany("INSERT INTO p_shortlist VALUES (?,0,1,1,'x')", [(i,) for i in ids])


def shares(b=0.0, u=0.0, m=0.0):
    return {"bath": b, "unclothed": u, "medical": m, "none": 1 - b - u - m}


class Fake:
    """Every picture is a bath; `stop` raises after that many batches, `broken` cannot be read."""

    def __init__(self, stop=None, broken=()):
        self.stop, self.broken, self.seen = stop, broken, []

    def stream(self, items):
        for n in range(0, len(items), 2):
            if self.stop is not None and n // 2 >= self.stop:
                raise KeyboardInterrupt
            self.seen += [k for k, _ in items[n:n + 2]]
            yield [(k, ValueError("bad") if k in self.broken else shares(b=.9)) for k, _ in items[n:n + 2]]


def proxies(tmp_path, *ids):
    for i in ids:
        (tmp_path / "proxies" / f"{i}.jpg").write_bytes(b"x")


def test_run_stops_and_restarts_without_duplicates(db, tmp_path):
    proxies(tmp_path, 1, 2, 3, 4, 5, 10)
    (tmp_path / "proxies" / ".6.part").write_bytes(b"x")  # still being fetched
    with pytest.raises(KeyboardInterrupt):
        sensitive.run(db, "all", scorer=Fake(stop=1))
    assert db.execute("SELECT count(*) FROM p_sensitive").fetchone()[0] == 2
    second = Fake()
    assert sensitive.run(db, "all", scorer=second) == 0
    assert second.seen == [3, 4, 5]
    assert [r[0] for r in db.execute("SELECT media_id FROM p_sensitive ORDER BY 1")] == [1, 2, 3, 4, 5]
    third = Fake()
    assert sensitive.run(db, "all", scorer=third) == 0 and third.seen == []


def test_run_choices_and_unreadable(db, tmp_path):
    proxies(tmp_path, 1, 2, 3, 4)
    shortlist(db, 1, 2, 9)
    fake = Fake(broken=(2,))
    assert sensitive.run(db, "shortlist", scorer=fake) == 1
    assert fake.seen == [1, 2]
    assert db.execute("SELECT media_id, label, flagged FROM p_sensitive").fetchall() == [(1, "bath", 1)]
    held = score.held_back(db)  # the rule `select` and `sheets.py` use
    assert held[1] == ("flagged", "bath") and held[2][0] == held[9][0] == "not looked at"
    ids = Fake()
    sensitive.run(db, "ids", {3, 9}, scorer=ids)
    assert ids.seen == [3]


def test_new_prompts_score_again_and_new_thresholds_do_not(db, tmp_path, monkeypatch):
    proxies(tmp_path, 1, 2)
    sensitive.run(db, "all", scorer=Fake())
    monkeypatch.setattr(sensitive, "THRESHOLD", {"bath": .95, "unclothed": .5, "medical": .5})
    fake = Fake()
    sensitive.run(db, "all", scorer=fake)
    assert fake.seen == []
    rows = db.execute("SELECT media_id, label, flagged, model FROM p_sensitive").fetchall()
    assert rows == [(1, "bath", 0, sensitive.model_name()), (2, "bath", 0, sensitive.model_name())]
    assert sensitive.decide(db) == 0
    monkeypatch.setattr(sensitive, "SCORER", "other prompts")
    sensitive.run(db, "all", scorer=fake)
    assert fake.seen == [1, 2]
    assert db.execute("SELECT count(*), count(DISTINCT media_id) FROM p_sensitive_scores").fetchone() == (2, 2)


def test_verdict(monkeypatch):
    monkeypatch.setattr(sensitive, "THRESHOLD", {"bath": .1, "unclothed": .2, "medical": .1})
    assert sensitive.verdict(shares(b=.9, u=.05)) == ("bath", .9, 1)
    assert sensitive.verdict(shares(m=.1)) == ("medical", .1, 1)               # flagged, so never 'none'
    assert sensitive.verdict(shares(u=.19, m=.1)) == ("medical", .1, 1)        # the label that is over its threshold
    assert sensitive.verdict(shares(u=.19)) == ("none", pytest.approx(.81), 0)
    assert sensitive.verdict(shares()) == ("none", 1, 0)


def test_importing_loads_no_heavy_library():
    code = "import sys, sensitive; print([m for m in ('torch', 'transformers', 'cv2', 'numpy') if m in sys.modules])"
    out = subprocess.run([sys.executable, "-c", code], cwd=sensitive.Path(sensitive.__file__).parent, capture_output=True, text=True)
    assert out.stdout.strip() == "[]", out.stderr
