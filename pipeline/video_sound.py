"""What a stretch of sound is (YAMNet) and what is said in it (Whisper). Both run on this Mac from local files.

  video_sound.py setup    turn OpenAI's checkpoint into the MLX files Whisper is run from (once)

Sources, checksums and licences: LICENSE-NOTES.md. Nothing here prints or logs a transcript.
"""
import hashlib
import json
import sys
import threading
import zipfile

import numpy as np

import facelib
from video_media import AUDIO_HZ

YAMNET = facelib.MODELS / "yamnet.tflite"
WHISPER = facelib.MODELS / "whisper-large-v3-turbo-mlx"
CHECKPOINT = facelib.MODELS / "large-v3-turbo.pt"
CHECKPOINT_SHA = "aff26ae408abcba5fbf8813c21e62b0941638c5f6eebfb145be0c9839262a19a"
# The attention heads OpenAI publishes for word times of this model (whisper/__init__.py).
ALIGNMENT_HEADS = b"ABzY8j^C+e0{>%RARaKHP%t(lGR*)0g!tONPyhe`"

HOP, WINDOW = 0.5, 0.975                      # seconds between YAMNet windows, and their length
DB, SPEECH, CHILD_VOICE, LAUGH, CRY = range(5)  # columns of a timeline
WIDTH = 5
CLASSES = {
    SPEECH: ("Speech", "Child speech, kid speaking", "Conversation", "Narration, monologue", "Babbling"),
    CHILD_VOICE: ("Child speech, kid speaking", "Babbling", "Children shouting", "Child singing"),
    LAUGH: ("Laughter", "Baby laughter", "Giggle", "Snicker", "Belly laugh", "Chuckle, chortle"),
    CRY: ("Crying, sobbing", "Baby cry, infant cry", "Whimper", "Wail, moan"),
}
# The laugh values were set on public recordings; crying is what gets mistaken for a laugh.
SILENT_DB, SPEECH_MIN, LAUGH_MIN, HEARD_MIN = -55.0, 0.30, 0.08, 0.10
_local = threading.local()


def _yamnet():
    if not hasattr(_local, "net"):
        from ai_edge_litert.interpreter import Interpreter
        _local.net = Interpreter(str(YAMNET), num_threads=1)
        _local.net.allocate_tensors()
        with zipfile.ZipFile(YAMNET) as z:
            names = z.read("yamnet_label_list.txt").decode().splitlines()
        _local.columns = {c: [names.index(n) for n in wanted] for c, wanted in CLASSES.items()}
    return _local.net, _local.columns


def level_db(samples: np.ndarray) -> float:
    return float(10 * np.log10(np.mean(np.square(samples, dtype=np.float64)) + 1e-10)) if len(samples) else -100.0


def timeline(samples: np.ndarray, pool=None) -> np.ndarray:
    """One row per HOP: level in dBFS and the best score of each class. Row i describes i*HOP .. i*HOP+WINDOW."""
    size = round(WINDOW * AUDIO_HZ)

    def row(i):
        part = samples[round(i * HOP * AUDIO_HZ):][:size]
        db = level_db(part)
        if db < SILENT_DB:
            return db, 0.0, 0.0, 0.0, 0.0
        net, columns = _yamnet()
        net.set_tensor(net.get_input_details()[0]["index"], np.pad(part, (0, size - len(part))).astype(np.float32))
        net.invoke()
        scores = net.get_tensor(net.get_output_details()[0]["index"])[0]
        return db, *(float(scores[columns[c]].max()) for c in (SPEECH, CHILD_VOICE, LAUGH, CRY))

    n = int(np.ceil(max(0, len(samples) / AUDIO_HZ - WINDOW / 2) / HOP))
    return np.array(list((pool.map if pool else map)(row, range(n))), np.float32).reshape(-1, WIDTH)


def classify(rows: np.ndarray) -> str:
    """'silent' | 'laugh' | 'speech' | 'ambient' for the timeline rows of one stretch."""
    if not len(rows) or rows[:, DB].max() < SILENT_DB:
        return "silent"
    laugh = (rows[:, LAUGH] >= LAUGH_MIN) & (rows[:, LAUGH] > 2 * rows[:, CRY])
    speech = (rows[:, SPEECH] >= SPEECH_MIN) & (rows[:, SPEECH] > rows[:, CRY])
    # A laugh is short and is what makes the moment, so two windows are enough even when somebody also talks.
    if laugh.sum() >= 2:
        return "laugh"
    return "speech" if speech.sum() >= max(1, 0.2 * len(rows)) else "ambient"


def transcribe(samples: np.ndarray, language: str = "zh") -> list[tuple[float, float, str]]:
    """Words as (start, end, text) in seconds from the first sample. Uncertain passages are left out."""
    import mlx.core as mx
    import mlx_whisper
    from mlx_whisper.transcribe import ModelHolder
    if not (WHISPER / "config.json").is_file():
        raise SystemExit("Whisper is not set up: see LICENSE-NOTES.md, then run video_sound.py setup")
    ModelHolder.get_model(str(WHISPER), mx.float16).set_alignment_heads(ALIGNMENT_HEADS)
    out = mlx_whisper.transcribe(np.array(samples, np.float32), path_or_hf_repo=str(WHISPER), language=language,
                                 word_timestamps=True, condition_on_previous_text=False, verbose=None)
    words, line = [], timeline(samples)
    heard = lambda a, b: (line[max(0, int((a - WINDOW) / HOP) + 1):int(b / HOP) + 1, SPEECH] >= HEARD_MIN).any()
    for s in out["segments"]:
        # Whisper invents fluent sentences on noise and silence. These are its own signs of that, and below a word
        # only counts where YAMNet hears at least a trace of speech.
        if s["no_speech_prob"] > 0.6 or s["avg_logprob"] < -1.0 or s["compression_ratio"] > 2.4:
            continue
        words += [(float(w["start"]), float(w["end"]), w["word"]) for w in s["words"] if heard(w["start"], w["end"])]
    return words


def setup() -> None:
    import mlx.core as mx
    import torch
    with open(CHECKPOINT, "rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != CHECKPOINT_SHA:
            raise SystemExit("the checkpoint does not match OpenAI's checksum")
    data = torch.load(CHECKPOINT, map_location="cpu", weights_only=True)
    weights = {}
    for k, v in data["model_state_dict"].items():
        if k == "encoder.positional_embedding":  # computed by the MLX model itself
            continue
        if "conv" in k and v.ndim == 3:
            v = v.swapaxes(1, 2)
        weights[k.replace("mlp.0", "mlp1").replace("mlp.2", "mlp2")] = mx.array(v.float().numpy()).astype(mx.float16)
    WHISPER.mkdir(exist_ok=True)
    mx.save_safetensors(str(WHISPER / "weights.safetensors"), weights)
    (WHISPER / "config.json").write_text(json.dumps(data["dims"]))
    print(f"converted {len(weights)} tensors")


if __name__ == "__main__":
    if sys.argv[1:] != ["setup"]:
        raise SystemExit(__doc__)
    setup()
