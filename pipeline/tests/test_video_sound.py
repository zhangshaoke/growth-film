"""Sound classes, transcription and the choice of edges, on generated sound. The speech is macOS's own `say` voice."""
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

import clips
import gfdb
import verify_video
import video_media as media
import video_scan as vs
import video_sound as sound

needs_models = pytest.mark.skipif(not sound.YAMNET.exists() or not (sound.WHISPER / "config.json").exists(), reason="models not downloaded")
HZ = media.AUDIO_HZ
OFFLINE = ["sandbox-exec", "-p", "(version 1)(allow default)(deny network*)"]
CHINESE = "今天天气很好，我们一起去公园玩。[[slnc 900]]我想吃苹果和香蕉。"


@pytest.fixture(scope="module")
def said(tmp_path_factory):
    path = tmp_path_factory.mktemp("say") / "zh.wav"
    voices = subprocess.run(["say", "-v", "?"], capture_output=True, text=True).stdout.splitlines()
    voice = next((v for v in voices if "zh_CN" in v and v.startswith("Tingting")), None) or next(v for v in voices if "zh_CN" in v)
    subprocess.run(["say", "-v", voice.split("zh_CN")[0].strip(), "-o", str(path), f"--data-format=LEI16@{HZ}", CHINESE], check=True)
    return path


def tone(seconds, level=0.1):
    return (level * np.sin(2 * np.pi * 440 * np.arange(int(seconds * HZ)) / HZ)).astype(np.float32)


@needs_models
def test_sound_classes(said):
    kind = lambda x: sound.classify(sound.timeline(x))
    speech = np.frombuffer(media.run(["ffmpeg", "-v", "error", "-i", said, "-f", "f32le", "-"]), np.float32)
    assert kind(speech) == "speech" and kind(speech * 0.1) == "speech"
    assert kind(tone(5)) == "ambient"
    assert kind(np.random.default_rng(1).normal(0, 0.02, 5 * HZ).astype(np.float32)) == "ambient"
    assert kind(np.zeros(5 * HZ, np.float32)) == kind(tone(5, 0.0005)) == kind(np.zeros(0, np.float32)) == "silent"
    # A stretch is judged on its own rows only: silence, then speech, then a tone.
    line = sound.timeline(np.concatenate([np.zeros(4 * HZ, np.float32), speech[:4 * HZ], tone(4)]))
    assert [sound.classify(vs.sound_rows(line, a, a + 3.5)) for a in (0, 4, 8.5)] == ["silent", "speech", "ambient"]


def test_laugh_beats_speech_needs_two_windows_and_is_not_crying():
    rows = np.array([[-20, .9, 0, 0, 0]] * 6, np.float32)
    assert sound.classify(rows) == "speech"
    rows[2, sound.LAUGH] = .6
    assert sound.classify(rows) == "speech"
    rows[3, sound.LAUGH] = .6
    assert sound.classify(rows) == "laugh"
    rows[:, sound.CRY] = .95
    assert sound.classify(rows) == "ambient"


@needs_models
def test_transcription_works_with_the_network_off(said):
    code = f"""
import socket, numpy as np, video_media as m, video_sound as s
try:
    socket.create_connection(("1.1.1.1", 443), 3); print("ONLINE")
except PermissionError: print("OFFLINE")
x = np.frombuffer(m.run(["ffmpeg", "-v", "error", "-i", {str(said)!r}, "-f", "f32le", "-"]), np.float32)
print(s.classify(s.timeline(x)))
for a, b, w in s.transcribe(x): print(round(a, 2), round(b, 2), w)
print(sum(len(s.transcribe(n)) for n in (np.zeros(80000, np.float32), np.random.default_rng(1).normal(0, .02, 80000).astype(np.float32))))
"""
    out = subprocess.run([*OFFLINE, sys.executable, "-c", code], capture_output=True, text=True, cwd=Path(sound.__file__).parent)
    assert out.returncode == 0, out.stderr[-800:]
    lines = out.stdout.splitlines()
    assert lines[:2] == ["OFFLINE", "speech"] and lines[-1] == "0"
    words = [l.split(" ", 2) for l in lines[2:-1]]
    text = "".join(w[2] for w in words)
    assert "公园" in text and "香蕉" in text
    gap = max(float(b[0]) - float(a[1]) for a, b in zip(words, words[1:]))
    assert gap > 0.4  # the 0.9 s pause is visible in the word times


def test_edges_avoid_words_and_find_the_quiet():
    x = tone(12)
    quiet = lambda a, b: x.__setitem__(slice(int(a * HZ), int(b * HZ)), 0)
    quiet(2.5, 2.7), quiet(7.3, 7.5)
    words = [(1.0, 2.5, "a"), (2.7, 5.0, "b"), (5.0, 7.3, "c"), (7.5, 9.0, "d")]
    a, b = clips.edges(13, 18, (10, 22), words, x, 10)     # everything is 10 s into the video
    assert 12.5 <= a <= 12.7 and 17.3 <= b <= 17.5
    assert clips.edges(13, 18, (13, 18), [(1.0, 9.0, "a")], x, 10) is None                 # one long word: no start
    a, b = clips.edges(10, 13, (10, 13), [], x, 10)
    assert (round(a, 3), round(b, 3)) == (10, 13)                                          # nothing to give at 3 s
    a, b = clips.edges(10, 18, (10, 22), [], x, 10)
    assert clips.MIN_S <= b - a <= clips.MAX_S + 1e-6


@needs_models
def test_choose_and_cut_end_to_end(said, tmp_path, monkeypatch, capsys):
    """A generated video with a scan row written by hand: excerpts, words, files, re-runs, verify."""
    monkeypatch.setattr(gfdb, "GF_DATA", tmp_path / "data")
    monkeypatch.setattr(gfdb, "NAS_ROOT", tmp_path / "nas")
    (tmp_path / "data").mkdir()
    (tmp_path / "nas/pictures").mkdir(parents=True)
    db = clips.open_db()
    db.execute("INSERT INTO meta VALUES ('child_birthday','2018-06-22')")  # made up
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=1280x720:rate=30:duration=24", "-i", said, "-af", "adelay=6000:all=1,apad,atrim=end=24",
                    "-pix_fmt", "yuv420p", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac_at", str(tmp_path / "nas/pictures/a.mp4")], check=True, timeout=30)
    info = media.probe(tmp_path / "nas/pictures/a.mp4")
    s = np.array([(i * .5, 2 if 4 <= i <= 40 else 0, .7, .4, .3, .1, .2) for i in range(49)], np.float32)
    line = sound.timeline(media.audio(tmp_path / "nas/pictures/a.mp4", info))
    for i, name in ((1, "a"), (2, "gone")):
        db.execute("INSERT INTO media (id, path, kind, taken_at, taken_src) VALUES (?,?,'video','2020-02-01T10:00:00','filename')", (i, f"pictures/{name}.mp4"))
        vs.store(db, i, "ok", dict(info=info, step=.5, samples=s, sound=line, spans=[
            dict(start_s=2.0, end_s=20.0, **vs.describe(s[4:41], 720, 1280, False), audio_kind="speech")]), 0, 0)
    assert clips.choose(db, 8, "zh") == 0
    rows = db.execute("SELECT id, media_id, start_s, end_s, has_child, audio_kind, speech_text, score FROM clips ORDER BY score DESC").fetchall()
    assert rows and {r[1] for r in rows} == {1} and all(3 <= r[3] - r[2] <= 8.001 and r[2] >= 2 and r[3] <= 20 for r in rows)
    assert rows[0][5] == "speech" and any(w in "".join(r[6] or "" for r in rows) for w in ("公园", "香蕉"))
    clips.choose(db, 8, "zh")
    assert db.execute("SELECT count(*) FROM clips").fetchone()[0] == len(rows)
    assert clips.cut(db, 8, None) == 0 and clips.cut(db, 8, None) == 0
    assert verify_video.verify(db) == 0
    out = capsys.readouterr()
    assert f"'already cut': {len(rows)}" in out.out and "file is missing" in out.out
    assert not any(w in out.out + out.err for w in ("公园", "香蕉", "天气", "苹果"))  # no transcript in any output
    # verify notices what it should notice
    (tmp_path / f"data/clips/{rows[0][0]}.mp4").write_bytes(b"x")
    (tmp_path / "data/clips/stray.mp4").write_bytes(b"x")
    db.execute("UPDATE clips SET end_s=end_s+9 WHERE id=?", (rows[-1][0],))
    assert verify_video.verify(db) == 1
    assert capsys.readouterr().out.count("FAIL") >= 4
