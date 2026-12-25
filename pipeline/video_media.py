"""ffmpeg and file helpers of the video track: probing, upright SDR frames, mono audio, copies that survive a lost NAS."""
import atexit
import functools
import json
import shutil
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np

import gfdb

AUDIO_HZ = 16000
FF = ["ffmpeg", "-v", "error", "-nostdin", "-hwaccel", "videotoolbox"]


class NasGone(Exception):
    """NAS_ROOT stopped answering. The caller stops without marking the file as bad."""


class BadMedia(Exception):
    """This one file cannot be used. The message never holds a path."""


def nas_ok() -> bool:
    """Asked from a separate process, so a share that hangs cannot hang us."""
    try:
        return subprocess.run(["test", "-d", str(gfdb.NAS_ROOT / "pictures")], timeout=15).returncode == 0
    except subprocess.TimeoutExpired:
        return False


def need_nas() -> None:
    if not nas_ok():
        raise SystemExit("NAS_ROOT is not mounted")


def run(cmd, timeout: float = 600) -> bytes:
    """Run ffmpeg or ffprobe. A failure is the file's fault only while the NAS still answers."""
    try:
        return subprocess.run([str(c) for c in cmd], capture_output=True, check=True, timeout=timeout).stdout
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
        if not nas_ok():
            raise NasGone from e
        raise BadMedia(f"{cmd[0]}: {type(e).__name__}") from e


# --- probing ---------------------------------------------------------------------------------------

@dataclass
class Info:
    width: int          # as displayed, after rotation
    height: int
    duration: float     # of the video stream, seconds
    transfer: str
    primaries: str
    matrix: str
    audio: int | None   # stream index
    channels: int

    @property
    def hdr(self) -> bool:
        return self.transfer in ("arib-std-b67", "smpte2084")


def probe(path) -> Info:
    d = json.loads(run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", path], 120))
    video = [s for s in d["streams"] if s["codec_type"] == "video" and not s["disposition"].get("attached_pic")]
    if not video:
        raise BadMedia("no video stream")
    v, side = video[0], video[0].get("side_data_list", [])
    if any(s.get("dv_profile") == 5 for s in side):
        raise BadMedia("Dolby Vision profile 5 has no HLG or SDR base layer")
    w, h = v["width"], v["height"]
    if any(abs(round(float(s.get("rotation", 0)))) % 180 == 90 for s in side):
        w, h = h, w
    # The first audio track is the plain stereo one; newer phones add a spatial track after it.
    audio = next((s for s in d["streams"] if s["codec_type"] == "audio" and s.get("codec_name")), None)
    matrix = v.get("color_space", "")
    if matrix in ("", "unknown", "reserved"):
        matrix = "bt709" if max(w, h) >= 1280 else "smpte170m"
    return Info(w, h, float(v.get("duration") or d["format"].get("duration") or 0), v.get("color_transfer", ""),
                v.get("color_primaries", ""), matrix, audio and audio["index"], audio["channels"] if audio else 0)


def fit(info: Info, edge: int) -> tuple[int, int]:
    """Even size with the long edge at most `edge`; never enlarged."""
    k = min(1, edge / max(info.width, info.height))
    return tuple(max(2, round(s * k / 2) * 2) for s in (info.width, info.height))


# --- colour ----------------------------------------------------------------------------------------
# This ffmpeg has no zscale or libplacebo, and its `tonemap` filter needs linear light. The whole conversion
# is therefore one 3D table made here, which also makes it testable against the formulas.

WHITE = 203.0       # nits of HDR reference white (ITU-R BT.2408)
PEAK = 1000.0       # nits of the nominal HLG display (ITU-R BT.2100)
KNEE = 0.6          # below 0.6 of reference white nothing is compressed
MATRIX = {"bt709": "bt709", "bt2020nc": "bt2020", "bt2020c": "bt2020", "smpte170m": "smpte170m", "bt470bg": "bt470bg"}
LUMA_2020 = np.array([0.2627, 0.6780, 0.0593])
TO_709 = {
    "bt2020": np.array([[1.6605, -0.5876, -0.0728], [-0.1246, 1.1329, -0.0083], [-0.0182, -0.1006, 1.1187]]),
    "smpte432": np.array([[1.2249, -0.2247, 0.0], [-0.0420, 1.0419, 0.0], [-0.0197, -0.0786, 1.0979]]),
}


def to_sdr(rgb: np.ndarray, transfer: str, primaries: str) -> np.ndarray:
    """Signal values 0..1 in, BT.709 signal for a 2.4 gamma display out (ITU-R BT.1886)."""
    e = np.asarray(rgb, float)
    if transfer == "arib-std-b67":
        a, b, c = 0.17883277, 0.28466892, 0.55991073
        scene = np.where(e <= 0.5, e ** 2 / 3, (np.exp((e - c) / a) + b) / 12)
        nits = PEAK * np.maximum(scene @ LUMA_2020, 1e-9)[..., None] ** 0.2 * scene
    elif transfer == "smpte2084":
        p = e ** (1 / 78.84375)
        nits = 10000 * (np.maximum(p - 0.8359375, 0) / (18.8515625 - 18.6875 * p)) ** (1 / 0.1593017578125)
    else:
        nits = WHITE * e ** 2.4
    x = nits / WHITE
    if transfer in ("arib-std-b67", "smpte2084"):
        # Scale by the brightest channel, so hue stays; highlights roll off smoothly up to PEAK.
        m = np.maximum(x.max(axis=-1, keepdims=True), 1e-9)
        t, s = (m - KNEE) / (PEAK / WHITE - KNEE), (PEAK / WHITE - KNEE) / (1 - KNEE)
        x = x * np.where(m <= KNEE, m, KNEE + (1 - KNEE) * s * t / (1 + (s - 1) * np.maximum(t, 0))) / m
    if primaries in TO_709:
        x = x @ TO_709[primaries].T
    return np.clip(x, 0, 1) ** (1 / 2.4)


@functools.cache
def _table_dir() -> Path:
    d = tempfile.mkdtemp(prefix="gf-lut-")
    atexit.register(shutil.rmtree, d, True)
    return Path(d)


@functools.cache
def table(transfer: str, primaries: str, n: int = 65) -> Path:
    g = np.linspace(0, 1, n)
    b, gr, r = np.meshgrid(g, g, g, indexing="ij")  # .cube order: red changes fastest
    out = to_sdr(np.stack([r, gr, b], -1).reshape(-1, 3), transfer, primaries)
    path = _table_dir() / f"{transfer or 'sdr'}-{primaries}.cube"
    np.savetxt(path, out, "%.6f", header=f"LUT_3D_SIZE {n}", comments="")
    return path


def sdr_chain(info: Info, size: tuple[int, int]) -> str:
    """Filters that turn a decoded frame into BT.709 limited-range yuv420p of `size`."""
    scale = f"scale={size[0]}:{size[1]}:flags=bicubic+accurate_rnd+full_chroma_int:in_color_matrix={MATRIX.get(info.matrix, 'auto')}"
    tag = "setparams=color_primaries=bt709:color_trc=bt709"
    out = "scale=out_color_matrix=bt709:out_range=tv:flags=accurate_rnd+full_chroma_int,format=yuv420p,setsar=1"
    if info.hdr or info.primaries in TO_709:
        primaries = info.primaries if info.primaries in TO_709 else "bt2020" if info.hdr else "bt709"
        return f"{scale},format=gbrp16le,lut3d=file={table(info.transfer if info.hdr else '', primaries)},{tag},{out}"
    return f"{scale}:out_color_matrix=bt709:out_range=tv,format=yuv420p,setsar=1,{tag}"


# --- decoding --------------------------------------------------------------------------------------

def frames(path, info: Info, edge: int, step: float):
    """Upright SDR frames as (time, rgb), one every `step` seconds: what is on screen at exactly that time."""
    w, h = size = fit(info, edge)
    # Sampling comes first, so only the kept frames are converted. round=up never shows a later frame early.
    vf = f"fps={1 / step:.6f}:round=up:start_time=0,{sdr_chain(info, size)}"
    cmd = [*FF, "-i", str(path), "-map", "0:V:0", "-an", "-vf", vf, "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
    with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0) as p:
        try:
            n = 0
            while True:
                buf = bytearray()
                while len(buf) < w * h * 3 and (part := p.stdout.read(w * h * 3 - len(buf))):
                    buf += part
                if len(buf) < w * h * 3:
                    break
                yield n * step, np.frombuffer(buf, np.uint8).reshape(h, w, 3)
                n += 1
            if p.wait() or not n:
                raise BadMedia("ffmpeg could not decode the video")
        finally:
            p.kill()


def audio(path, info: Info, start: float = 0, length: float | None = None) -> np.ndarray:
    """Mono 16 kHz samples; index 0 is `start` on the video's clock. Empty when there is no sound track."""
    if info.audio is None:
        return np.zeros(0, np.float32)
    cut = ["-t", f"{length:.3f}"] if length else []
    raw = run(["ffmpeg", "-v", "error", "-nostdin", "-ss", f"{start:.3f}", "-i", path, "-map", f"0:{info.audio}", "-vn", *cut,
               "-af", "aresample=async=1:first_pts=0", "-ac", "1", "-ar", AUDIO_HZ, "-f", "f32le", "-"])
    return np.frombuffer(raw, np.float32)


# --- working copies --------------------------------------------------------------------------------

def copy_local(src: Path, dst: Path, stall_s: float = 60) -> float:
    """Copy in 8 MB pieces and return the seconds it took. A read that stands still counts as a lost NAS."""
    state = {"bytes": 0, "error": None, "done": False}
    if not src.is_file():
        raise BadMedia("file is missing") if nas_ok() else NasGone()
    if shutil.disk_usage(dst.parent).free < src.stat().st_size + 10e9:
        raise SystemExit("less than 10 GB free disk space")

    def work():
        try:
            with open(src, "rb") as a, open(dst, "wb") as b:
                while piece := a.read(8 << 20):
                    b.write(piece)
                    state["bytes"] += len(piece)
        except OSError as e:
            state["error"] = e
        state["done"] = True

    start = moved = time.time()
    t = threading.Thread(target=work, daemon=True)
    t.start()
    last = 0
    while not state["done"]:
        t.join(0.5)
        if state["bytes"] != last:
            last, moved = state["bytes"], time.time()
        elif time.time() - moved > stall_s:
            raise NasGone
    if state["error"]:
        raise BadMedia(f"copy: {type(state['error']).__name__}") if nas_ok() else NasGone()
    return time.time() - start
