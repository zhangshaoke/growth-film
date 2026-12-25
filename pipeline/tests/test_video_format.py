"""Decoding, colour and cutting, on generated clips only."""
import json
import subprocess

import numpy as np
import pytest

import clips
import gfdb
import video_media as media


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(gfdb, "GF_DATA", tmp_path / "data")
    monkeypatch.setattr(gfdb, "NAS_ROOT", tmp_path / "nas")
    for d in ("data/motion", "data/clips", "nas/pictures"):
        (tmp_path / d).mkdir(parents=True)
    return tmp_path


def ff(*args, stdin=None):
    subprocess.run(["ffmpeg", "-v", "error", "-y", *map(str, args)], check=True, input=stdin)


def streams(path):
    return json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(path)], capture_output=True, check=True).stdout)["streams"]


# Black until 5 s, then the top half turns white; a tone starts at 5 s too. 10 s in all.
def event_clip(path, size="1920x1080", rate=30, extra=(), vf="null", tags="bt709:color_trc=bt709:colorspace=bt709", pix="yuv420p"):
    ff("-f", "lavfi", "-i", f"color=black:size={size}:rate={rate}:duration=10", "-f", "lavfi", "-i",
       "aevalsrc='if(gte(t,5),0.1*sin(2*PI*440*t),0)':s=44100:d=10",
       "-vf", f"drawbox=0:0:iw:ih/2:white:fill:enable='gte(t,5)',{vf},format={pix},setparams=color_primaries={tags}",
       "-c:v", "libx265", "-preset", "ultrafast", "-x265-params", "log-level=none", "-tag:v", "hvc1", "-c:a", "aac", *extra, path)


def rotated(src, dst, degrees):
    ff("-display_rotation", degrees, "-i", src, "-c", "copy", dst)


def gray(path, w, h):
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-f", "rawvideo", "-pix_fmt", "gray", "-"], capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.uint8).reshape(-1, h, w)


HLG = "bt2020:color_trc=arib-std-b67:colorspace=bt2020nc"
CASES = {
    "hevc": (dict(), None, (1920, 1080)),
    "rotated": (dict(size="1280x720"), 90, (720, 1280)),
    "variable rate": (dict(rate=60, vf="select='not(mod(n,2))+gt(random(1),0.6)'", extra=("-fps_mode", "vfr")), None, (1920, 1080)),
    "hlg 4k60": (dict(size="3840x2160", rate=60, tags=HLG, pix="yuv420p10le"), None, (1920, 1080)),
    "pq": (dict(size="1280x720", tags="bt2020:color_trc=smpte2084:colorspace=bt2020nc", pix="yuv420p10le"), None, (1280, 720)),
}


@pytest.mark.parametrize("name", CASES)
def test_cut_meets_the_contract(root, name):
    options, turn, (w, h) = CASES[name]
    src, out = root / "a.mov", root / "data/clips/1.mp4"
    event_clip(src, **options)
    if turn:
        rotated(src, root / "b.mov", turn)
        src = root / "b.mov"
        assert any("rotation" in s for s in streams(src)[0]["side_data_list"])
    if name == "variable rate":
        assert streams(src)[0]["avg_frame_rate"] not in ("30/1", "60/1")
    if "hlg" in name:
        assert streams(src)[0]["color_transfer"] == "arib-std-b67"
    clips.encode(src, out, 3.5, 4.3)
    assert clips.check_file(out, 4.3) == []
    v, a = streams(out)
    assert (v["codec_name"], a["codec_name"], v["width"], v["height"]) == ("h264", "aac", w, h)
    assert (v["color_transfer"], v["color_primaries"], v["color_space"], v["r_frame_rate"], v["nb_frames"]) == ("bt709", "bt709", "bt709", "30/1", "129")
    # Upright: the box is at the top. For -display_rotation 90 the picture turns counter-clockwise, so it is on the left.
    g = gray(out, w, h)
    lit, dark = (g[:, :, :w // 4], g[:, :, -w // 4:]) if turn else (g[:, :h // 4], g[:, -h // 4:])
    assert lit[-1].mean() > 200 and dark[-1].mean() < 25 and len(list(root.glob("data/clips/.*"))) == 0
    # The event at 5 s of the original is at 1.5 s of the excerpt, in picture and in sound.
    assert abs(int(np.argmax(lit.mean(axis=(1, 2)) > 120)) - 45) <= 1
    sound = media.audio(out, media.probe(out))
    assert abs(np.argmax(np.abs(sound) > 0.03) / media.AUDIO_HZ - 1.5) < 0.05
    assert abs(np.sqrt(np.mean(sound[32000:64000] ** 2)) / (0.1 / np.sqrt(2)) - 1) < 0.03  # level untouched


def test_check_file_rejects_a_plain_copy(root):
    event_clip(root / "a.mov", size="640x360", tags=HLG, pix="yuv420p10le")
    assert {"video codec", "not SDR"} <= set(clips.check_file(root / "a.mov", 10))
    ff("-i", root / "a.mov", "-c:v", "libx264", "-r", "25", "-pix_fmt", "yuv420p", root / "b.mp4")
    assert "frame rate" in clips.check_file(root / "b.mp4", 10)


def test_no_sound_track_becomes_silence_and_a_short_file_fails(root):
    ff("-f", "lavfi", "-i", "testsrc=size=640x360:rate=30:duration=4", root / "a.mp4")
    clips.encode(root / "a.mp4", root / "b.mp4", 0, 4)
    assert clips.check_file(root / "b.mp4", 4) == []
    with pytest.raises(media.BadMedia):
        clips.encode(root / "a.mp4", root / "c.mp4", 2, 4)
    assert not (root / "c.mp4").exists()


def test_tone_curve_anchors():
    at = lambda v, trc, prim="bt2020": media.to_sdr(np.full(3, v), trc, prim)
    # ITU-R BT.2408: 75% HLG and 58% PQ are both 203 nits, so they must land on the same grey.
    assert np.allclose(at(0.75, "arib-std-b67"), at(0.5807, "smpte2084"), atol=0.005)
    assert 0.88 < at(0.75, "arib-std-b67")[0] < 0.94 and at(1.0, "arib-std-b67")[0] > 0.995 and at(0, "arib-std-b67")[0] < 0.01
    # Below the knee light is only rescaled: 50% HLG is 1/12 of scene white, 1000 * (1/12)^1.2 nits.
    assert np.allclose(at(0.5, "arib-std-b67"), (1000 * (1 / 12) ** 1.2 / 203) ** (1 / 2.4), atol=0.002)
    ramp = media.to_sdr(np.repeat(np.linspace(0, 1, 200)[:, None], 3, 1), "arib-std-b67", "bt2020")
    assert (np.diff(ramp[:, 0]) >= 0).all() and np.ptp(ramp, axis=1).max() < 0.003
    assert np.allclose(at(0.4, "", "smpte432"), 0.4, atol=0.002)


@pytest.mark.parametrize("transfer", ["arib-std-b67", "smpte2084"])
def test_hdr_patches_come_out_at_the_computed_colour(root, transfer):
    patches = np.array([[.1] * 3, [.3] * 3, [.5] * 3, [.75] * 3, [.55, .42, .36], [.3, .5, .3], [.3, .35, .6], [.65, .6, .4]])
    row = np.repeat((patches * 65535).astype(np.uint16), 80, axis=0)
    raw = np.broadcast_to(row, (60, 360, 640, 3)).tobytes()
    ff("-f", "rawvideo", "-pix_fmt", "rgb48le", "-s", "640x360", "-r", "30", "-i", "-",
       "-vf", f"scale=out_color_matrix=bt2020:out_range=tv,format=yuv420p10le,setparams=color_primaries=bt2020:color_trc={transfer}:colorspace=bt2020nc:range=tv",
       "-c:v", "libx265", "-preset", "ultrafast", "-crf", "5", "-x265-params", "log-level=none", root / "a.mov", stdin=raw)
    clips.encode(root / "a.mov", root / "b.mp4", 0, 1)
    info = media.probe(root / "b.mp4")
    assert not info.hdr
    _, got = next(media.frames(root / "b.mp4", info, 640, 0.5))
    got = np.array([got[100:260, i * 80 + 20:i * 80 + 60].mean(axis=(0, 1)) for i in range(8)]) / 255
    want = media.to_sdr(patches, transfer, "bt2020")
    off = np.abs(got - want).max(axis=1)
    # The sixth patch lies on the edge of BT.709, where the table is coarse for the near-black red channel.
    assert np.delete(off, 5).max() < 0.02 and off[5] < 0.03, off.round(3)


def test_live_photo_by_media_id(root, capsys):
    db = clips.open_db()
    for i, kind in ((1, "live"), (2, "live"), (3, "photo")):
        db.execute("INSERT INTO media (id, path, kind, taken_at, taken_src) VALUES (?,?,?,'2019-10-01T00:00:00','filename')", (i, f"pictures/{i}.jpg", kind))
    db.execute("INSERT INTO face_groups (id, face_count, media_count) VALUES (7,1,1)")
    db.execute("INSERT INTO group_decisions VALUES (7,'child','t')")
    db.execute("INSERT INTO faces (id, media_id, group_id, x, y, w, h, source) VALUES (1,1,7,.4,.2,.2,.2,'qumagie')")
    ff("-f", "lavfi", "-i", "testsrc=size=1440x1080:rate=30:duration=2.9", "-f", "lavfi", "-i", "anullsrc=d=2.9", "-shortest",
       "-c:v", "libx265", "-preset", "ultrafast", "-x265-params", "log-level=none", root / "flat.mov")
    rotated(root / "flat.mov", root / "data/motion/1.mov", -90)
    assert clips.live(db, [1]) == 0
    assert clips.live(db, [1, 2, 3]) == 1 and "motion file is missing" in capsys.readouterr().out
    rows = db.execute("SELECT id, media_id, start_s, end_s, has_child, audio_kind, speech_text, clip_path FROM clips").fetchall()
    assert [(r[1:3], r[4:7]) for r in rows] == [((1, 0.0), (1, "silent", None))] and abs(rows[0][3] - 2.9) < 0.04
    assert clips.check_file(root / "data" / rows[0][7], rows[0][3]) == []
    assert (streams(root / "data" / rows[0][7])[0]["width"], db.execute("SELECT round(focus_x,3), round(focus_y,3) FROM p_video_clip").fetchone()) == (1080, (.5, .3))
