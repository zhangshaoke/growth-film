# Models used by the pipeline

Checked at the source on 2026-12-23. All models run on this Mac. They were downloaded once into
`$GF_DATA/models/`, which is outside git; nothing is sent anywhere.

| Use | Model | File and SHA-256 | Licence at the source |
|---|---|---|---|
| Face detection | YuNet, `face_detection_yunet_2026may.onnx` | `yunet_2026may.onnx` `ebafce4e3c118d6554634be5c27ab333b4c047a9a8c3faf1d7cf93101c22f0f0` | MIT, [LICENSE](https://github.com/opencv/opencv_zoo/blob/main/models/face_detection_yunet/LICENSE) in the [model folder](https://github.com/opencv/opencv_zoo/tree/main/models/face_detection_yunet) |
| Face embedding (used for matching) | AuraFace v1, `glintr100.onnx`, revision `af6d057c9b0ec4071d4c49c80e3539258798b609` | `auraface_glintr100.onnx` `a7933ea5330113b01c9b60351d8f4c33003f145d8470ac5f0e52ee2effe25c60` | Apache 2.0, [model card and LICENSE.md](https://huggingface.co/fal/AuraFace-v1) |
| Face embedding (comparison only) | SFace, `face_recognition_sface_2021dec.onnx` | `sface_2021dec.onnx` `0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79` | Apache 2.0, [LICENSE](https://github.com/opencv/opencv_zoo/blob/main/models/face_recognition_sface/LICENSE) |

MIT and Apache 2.0 both allow private, non-commercial use. The AuraFace card says it was trained on
commercially and publicly available data so that it can be used commercially. That is the authors'
statement; it was not checked independently.

## Not used: InsightFace models

The usual first choice (`buffalo_l`, `antelopev2`) is limited to "non-commercial research purposes only" by
the [InsightFace README](https://github.com/deepinsight/insightface#license) and its
[model zoo](https://github.com/deepinsight/insightface/tree/master/model_zoo). A family film is
non-commercial but it is not research, so the terms do not clearly allow it.

What that costs, from the [AuraFace authors' own table](https://huggingface.co/blog/isidentical/auraface):
AuraFace scores 95.18 on CFP-FP and 96.10 on AgeDB, against 98.87 and 98.38 for ArcFace. Those are mostly
adult faces. Run `gapfill.py evaluate` to see the result on your library.

The AuraFace repository also carries a detector and landmark models. They are not downloaded or used.

## Not used: a smile model

OpenCV Zoo's [expression model](https://github.com/opencv/opencv_zoo/tree/main/models/facial_expression_recognition)
was checked on 2026-12-23. Its README says Apache 2.0, but the licence file it links to is missing. It is
reported on RAF-DB, whose [own page](http://whdeng.cn/RAF/model1.html) allows non-commercial research only. That is not
clearly fine, so `scores.smile` stays NULL. No model was added in step 2b-1.

## Libraries

ONNX Runtime (MIT), OpenCV (Apache 2.0), Pillow (MIT-CMU), pillow-heif (BSD-3-Clause, bundles LGPL libheif),
scikit-learn and NumPy (BSD-3-Clause). These are from general knowledge and were not re-checked for this step.

## Video track: sound models

Checked at the source on 2026-12-23. Both run on this Mac without a network connection; a test runs them with the network blocked.

| Use | Model | File and SHA-256 | Licence at the source |
|---|---|---|---|
| Kind of sound (speech, laughter, crying) | YAMNet, Google's MediaPipe build, [float32/1](https://storage.googleapis.com/mediapipe-models/audio_classifier/yamnet/float32/1/yamnet.tflite) | `yamnet.tflite` `4d8b4a53282dc83ef04e3e7dbc4fbc98082e34e44ed798e16c3a0cdd4c584faf` | Apache 2.0, [LICENSE](https://github.com/tensorflow/models/blob/master/LICENSE) of the repository that publishes [YAMNet](https://github.com/tensorflow/models/tree/master/research/audioset/yamnet). The download itself carries no licence file |
| Transcription | Whisper large-v3-turbo, OpenAI's own checkpoint | `large-v3-turbo.pt` `aff26ae408abcba5fbf8813c21e62b0941638c5f6eebfb145be0c9839262a19a`, the checksum in OpenAI's URL | MIT, [LICENSE](https://github.com/openai/whisper/blob/main/LICENSE), for code and weights |

Whisper runs from `whisper-large-v3-turbo-mlx/`, made from OpenAI's checkpoint on this Mac. No third-party conversion is used.
To make it again:

```sh
curl -o "$GF_DATA/models/large-v3-turbo.pt" https://openaipublic.azureedge.net/main/whisper/models/aff26ae408abcba5fbf8813c21e62b0941638c5f6eebfb145be0c9839262a19a/large-v3-turbo.pt
.venv-video/bin/python video_sound.py setup    # checks the checksum; the .pt file can be deleted afterwards
```

Libraries, from their package metadata: ai-edge-litert (Apache 2.0), mlx and mlx-whisper (MIT), PyTorch (BSD-3-Clause and other
permissive licences; conversion only), numba (BSD), SciPy (BSD), tiktoken (MIT). ffmpeg 9.1 from Homebrew is a GPL build with x264 and
x265; it is used as a program and not distributed. The AAC encoder is macOS's own. Test speech comes from macOS `say`.

The laugh rule was tuned on 105 recordings of [ESC-50](https://github.com/karolpiczak/ESC-50) (CC BY-NC 3.0). They were used for that
measurement only and deleted.

## Sensitive scenes

Checked at the source on 2026-12-23. Runs on this Mac; `sensitive.py calibrate` was run with the network blocked.

| Use | Model | Files and SHA-256 | Licence at the source |
|---|---|---|---|
| Bath, unclothed and hospital scenes | SigLIP 2 So400m patch14-384, Google's own upload, revision `e8e487298228002f3d8a82e0cd5c8ea9c567f57f` | in `siglip2-so400m-patch14-384/`: `model.safetensors` `9f4f4a49f908ef0c979bce8ff5a5c0e88882dc6c5dc4304387cbbd152558e2c2`, `tokenizer.json` `cb9140fae3ac5122c972d37adf83e1248471a38147ad76f8215c8872c6fd8322`, `tokenizer.model` `61a7b147390c64585d6c3543dd6fc636906c9af3865a5548f27f31aee1d4c8e2` (all equal to the checksums Hugging Face lists) | Apache 2.0, [model card](https://huggingface.co/google/siglip2-so400m-patch14-384) |

To fetch it again, download every file of that revision into `$GF_DATA/models/siglip2-so400m-patch14-384/`.

Libraries: PyTorch (BSD-3-Clause), Transformers, tokenizers and safetensors (Apache 2.0), sentencepiece (Apache 2.0). From
general knowledge, not re-checked.

Calibration pictures are in `$GF_DATA/models/sensitive-eval/`, outside git. `manifest.json` lists the source page and licence
of each: Wikimedia Commons (public domain, CC0, CC BY, CC BY-SA) and COCO 2017 (Flickr pictures under the Creative Commons
licence COCO records for each, most of them non-commercial). They are used for measurement on this Mac only.

The clip sheets use the same SigLIP 2 model as `sensitive.py`, with its libraries (`transformers`, `sentencepiece`, both Apache 2.0 from
general knowledge).
