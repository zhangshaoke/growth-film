"""Face detection and embedding on this Mac. Models and licences: LICENSE-NOTES.md."""
import io
import threading
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
import onnxruntime as ort
import pillow_heif
from PIL import Image, ImageCms, ImageOps

import gfdb

pillow_heif.register_heif_opener()
Image.MAX_IMAGE_PIXELS = 400_000_000
ort.set_default_logger_severity(3)
cv2.setNumThreads(1)

MODELS = gfdb.GF_DATA / "models"
LONG_EDGE = 2048
DETECTOR = "yunet_2026may@2048+1024+512"
SCALES = (2048, 1024, 512)  # YuNet finds faces of about 10-300 px, so large faces need smaller images
MIN_FACE_PX = 32            # shorter box side, measured on the 2048 px image
EMBEDDERS = {
    # name: (file, output size, RGB scaling)
    "auraface": ("auraface_glintr100.onnx", 512, lambda x: (x - 127.5) / 127.5),
    "sface": ("sface_2021dec.onnx", 128, lambda x: x),
}
ARC_TEMPLATE = np.array([[38.2946, 51.6963], [73.5318, 51.5014], [56.0252, 71.7366],
                         [41.5493, 92.3655], [70.7299, 92.2041]], np.float32)
_SRGB = ImageCms.createProfile("sRGB")
_local = threading.local()


@dataclass
class Face:
    box: tuple[float, float, float, float]  # x, y, w, h in pixels, clipped to the image
    score: float
    marks: np.ndarray  # 5x2: eyes, nose, mouth corners


def load_upright(source: Path | bytes, long_edge: int = LONG_EDGE) -> Image.Image:
    """Decode a still, rotate it upright, convert to sRGB and shrink to long_edge (never enlarge)."""
    im = Image.open(io.BytesIO(source) if isinstance(source, bytes) else source)
    icc = im.info.get("icc_profile")
    if im.format == "JPEG":
        im.draft(im.mode, (long_edge, long_edge))
    im = ImageOps.exif_transpose(im)
    if im.mode in ("RGBA", "LA", "PA") or "transparency" in im.info:
        im = im.convert("RGBA")
        im = Image.alpha_composite(Image.new("RGBA", im.size, "white"), im)
    if max(im.size) > long_edge:
        k = long_edge / max(im.size)
        im = im.resize([max(1, round(s * k)) for s in im.size], Image.Resampling.LANCZOS, reducing_gap=3)
    if icc and im.mode == "RGB":
        try:
            im = ImageCms.profileToProfile(im, ImageCms.ImageCmsProfile(io.BytesIO(icc)), _SRGB, outputMode="RGB")
        except ImageCms.PyCMSError:
            pass
    im = im.convert("RGB")
    im.info.clear()  # no EXIF, GPS or profile travels further
    return im


def iou(a, b) -> float:
    w = min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0])
    h = min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1])
    inter = max(w, 0) * max(h, 0)
    return inter / (a[2] * a[3] + b[2] * b[3] - inter) if inter else 0.0


def detect(rgb: np.ndarray, min_score: float, scales=SCALES, min_px: float = MIN_FACE_PX) -> list[Face]:
    if not hasattr(_local, "det"):
        _local.det = cv2.FaceDetectorYN.create(str(MODELS / "yunet_2026may.onnx"), "", (320, 320), 0.5, 0.3, 5000)
    height, width = rgb.shape[:2]
    bgr, found = rgb[:, :, ::-1], []
    for edge in scales:
        k = edge / max(height, width)
        if k > 1:
            if edge != min(scales) and max(height, width) > min(scales):
                continue
            k = 1.0
        size = (max(1, round(width * k)), max(1, round(height * k)))
        small = cv2.resize(bgr, size, interpolation=cv2.INTER_AREA) if k < 1 else np.ascontiguousarray(bgr)
        _local.det.setInputSize(size)
        rows = _local.det.detect(small)[1]
        for r in rows if rows is not None else ():
            r = r / np.array([k] * 14 + [1])
            x0, y0 = max(r[0], 0), max(r[1], 0)
            x1, y1 = min(r[0] + r[2], width), min(r[1] + r[3], height)
            if r[14] >= min_score and min(x1 - x0, y1 - y0) >= min_px:
                found.append(Face((float(x0), float(y0), float(x1 - x0), float(y1 - y0)), float(r[14]),
                                  r[4:14].reshape(5, 2).astype(np.float32)))
    kept: list[Face] = []
    for f in sorted(found, key=lambda f: -f.score):
        if all(iou(f.box, g.box) < 0.35 for g in kept):
            kept.append(f)
    return sorted(kept, key=lambda f: (f.box[0], f.box[1]))


def align(rgb: np.ndarray, marks: np.ndarray) -> np.ndarray:
    m, _ = cv2.estimateAffinePartial2D(marks, ARC_TEMPLATE, method=cv2.LMEDS)
    if m is None:
        m = np.float32([[1, 0, 0], [0, 1, 0]])
    return cv2.warpAffine(rgb, m, (112, 112), flags=cv2.INTER_LINEAR)


class Embedder:
    """L2-normalised embeddings; the face and its mirror image are averaged."""

    def __init__(self, name: str):
        file, self.dim, self.scale = EMBEDDERS[name]
        self.name = name
        self.batched = name == "auraface"
        providers = ["CoreMLExecutionProvider", "CPUExecutionProvider"] if self.batched else ["CPUExecutionProvider"]
        self.session = ort.InferenceSession(str(MODELS / file), providers=providers)
        self.input = self.session.get_inputs()[0].name

    def __call__(self, crops: list[np.ndarray]) -> np.ndarray:
        if not crops:
            return np.zeros((0, self.dim), np.float32)
        x = self.scale(np.stack(crops + [c[:, ::-1] for c in crops]).astype(np.float32).transpose(0, 3, 1, 2)).astype(np.float32)
        # CoreML recompiles the network for every new batch size, so the last batch is padded.
        step = 32 if self.batched else 1
        padded = np.concatenate([x, np.zeros((-len(x) % step, *x.shape[1:]), np.float32)])
        y = np.concatenate([self.session.run(None, {self.input: padded[i:i + step]})[0]
                            for i in range(0, len(padded), step)])[:len(x)]
        y /= np.linalg.norm(y, axis=1, keepdims=True)
        y = y[:len(crops)] + y[len(crops):]
        return (y / np.linalg.norm(y, axis=1, keepdims=True)).astype(np.float32)


def crop_thumb(im: Image.Image, box, width: int = 150) -> Image.Image:
    """Face crop in the size class of QuMagie's FaceThumb files (150 px wide)."""
    x, y, w, h = box
    mx, my = w * 0.15, h * 0.12
    area = (max(0, int(x - mx)), max(0, int(y - my)), min(im.width, round(x + w + mx)), min(im.height, round(y + h + my)))
    c = im.crop(area)
    return c.resize((width, max(1, round(width * c.height / c.width))), Image.Resampling.LANCZOS)
