"""Clip sheets on generated clips, with a stand-in for the classifier."""
import subprocess

import pytest
from PIL import Image

import clip_sheets as cs
import clips
import gfdb
import sensitive
import verify_video


class Fake:
    """Flags a frame that is mostly red. One prompt share per label, like sensitive.Scorer."""
    load = staticmethod(lambda data: Image.open(cs.io.BytesIO(data)).convert("RGB").resize((1, 1)).getpixel((0, 0)))
    seen = 0

    def scores(self, xs):
        Fake.seen += len(xs)
        return [{"bath": .9 if r > 180 and g < 80 else .01, "unclothed": .01, "medical": .01, "none": .1} for r, g, _ in xs]


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(gfdb, "GF_DATA", tmp_path)
    monkeypatch.setattr(gfdb, "NAS_ROOT", tmp_path / "nas")
    (tmp_path / "nas/pictures").mkdir(parents=True)
    db = clips.open_db()
    db.execute(cs.SCHEMA)
    db.execute("INSERT INTO meta VALUES ('child_birthday','2018-06-22')")  # made up
    # 1 landscape, 2 portrait, 3 red only at the end, 4 no_ai, 5 a copy of 4, 6 fine
    for i, (size, vf) in enumerate((("640x360", "null"), ("360x640", "null"), ("640x360", "drawbox=0:0:iw:ih:red:fill:enable='gte(t,3.2)'"),
                                    ("640x360", "null"), ("640x360", "null"), ("360x640", "null")), 1):
        name = tmp_path / f"nas/pictures/{i}.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"color=0x406080:size={size}:rate=30:duration=4", "-f", "lavfi", "-i", "sine=d=4",
                        "-vf", vf, "-pix_fmt", "yuv420p", "-shortest", str(name)], check=True)
        db.execute("INSERT INTO media (id, path, kind, taken_at, taken_src, bytes, duration_s) VALUES (?,?,'video',?,'filename',?,4)",
                   (i, f"pictures/{i}.mp4", f"2020-02-0{i}T10:00:00", 77 if i in (4, 5) else i))
        clips.add(db, i, "excerpt", dict(start=0.0, end=4.0, focus_x=.5, focus_y=.4, face=.2, confidence=.7, score=.5),
                  dict(start=0.0, end=4.0, kind="speech", text="秘密 words"))
    db.execute("INSERT INTO media_decisions VALUES (4,'no_ai',NULL,'t')")
    assert clips.cut(db, 9, None) == 0
    return db


def test_sheets_hold_back_and_say_nothing_else(db, capsys):
    assert set(cs.held(db).values()) == {"ban or no_ai", "not looked at"}
    assert cs.look(db, Fake()) == 0 and cs.look(db, None) == 0 and Fake.seen == 18      # the second run has nothing to score
    assert cs.held(db) == {3: "flagged: bath", 4: "ban or no_ai", 5: "ban or no_ai"}
    assert cs.build(db) == 3
    sheets = gfdb.GF_DATA / "sheets"
    text = (sheets / "clip-index.tsv").read_text()
    rows = [l.split("\t") for l in text.splitlines()]
    assert tuple(rows[0]) == cs.HEAD and [r[1] for r in rows[1:]] == ["1", "2", "6"] and "秘密" not in text and "pictures" not in text
    assert rows[1][3:10] == ["2020-02-01", "19", "4.00", "landscape", "speech", "1", "0.500"] and rows[2][6] == "portrait"
    page = Image.open(sheets / "clip-001.jpg")
    # Landscape rows are 225 high, portrait rows 400, both whole; label 30 and gap 8 each.
    assert page.size == (1216, 225 + 400 + 400 + 3 * 38) and len(list(sheets.glob("clip-*.jpg"))) == 1
    assert page.getpixel((20, 100))[2] > 100 and page.getpixel((20, 400)) == (255, 255, 255) and not page.getexif()
    capsys.readouterr()
    con = verify_video.sqlite3.connect(gfdb.GF_DATA / "index.db")
    # Spans are missing for these hand-made rows; everything about the sheets must pass.
    verify_video.verify(con)
    out = capsys.readouterr().out
    assert "PASS: 3 excerpts on 1 sheets" in out and "PASS: held-back excerpts on a sheet" in out and "PASS: sheets with metadata" in out
    db.execute("INSERT INTO media_decisions VALUES (1,'ban',NULL,'t')")
    verify_video.verify(con)
    assert "FAIL: held-back excerpts on a sheet" in capsys.readouterr().out
    assert cs.build(db) == 2 and "\t1\t1\t" not in (sheets / "clip-index.tsv").read_text()


def test_many_excerpts_fill_several_pages(monkeypatch):
    monkeypatch.setattr(cs, "row_image", lambda e: Image.new("RGB", (1216, 430)))
    pages = cs.lay_out([dict(id=i) for i in range(10)])
    assert [len(r) for _, r in pages] == [4, 4, 2]
