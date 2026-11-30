"""Runtime fixes so ClipsAI 0.2.1 (written for pyannote 3.x, last updated Jan 2024)
works with the pyannote.audio 4.x that current WhisperX requires.

ClipsAI's PyannoteDiarizer breaks on pyannote 4 in three ways:
  1. Pipeline.from_pretrained(..., use_auth_token=) was renamed to token=.
  2. Calling the pipeline with {"audio": path} makes pyannote decode the file
     through torchcodec, which only supports FFmpeg 4-7 shared libraries
     (Homebrew ships FFmpeg 9). We pass an in-memory waveform instead.
  3. The pipeline now returns a DiarizeOutput object; ClipsAI expects the
     pyannote Annotation, which lives at .speaker_diarization.

apply() patches ClipsAI in memory; nothing in site-packages is edited.
"""
from __future__ import annotations

import wave

import numpy as np

from .common import env

_applied = False


def _load_wav(path: str):
    """Read a PCM s16le .wav (what ClipsAI extracts) into a (1, T) float tensor."""
    import torch

    with wave.open(path, "rb") as w:
        sr, ch, width = w.getframerate(), w.getnchannels(), w.getsampwidth()
        raw = w.readframes(w.getnframes())
    if width != 2:
        raise ValueError(f"expected 16-bit PCM wav, got {width * 8}-bit: {path}")
    data = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    data = data.reshape(-1, ch).mean(axis=1)  # downmix to mono
    return torch.from_numpy(data).unsqueeze(0), sr


class _PipelineAdapter:
    """Wraps a pyannote 4 pipeline so it behaves like the 3.x one ClipsAI expects."""

    def __init__(self, pipeline):
        self._p = pipeline

    @property
    def device(self):
        return getattr(self._p, "device", None)

    def __call__(self, file: dict):
        if "audio" in file and "waveform" not in file:
            waveform, sr = _load_wav(file["audio"])
            file = {"waveform": waveform, "sample_rate": sr}
        out = self._p(file)
        return getattr(out, "speaker_diarization", out)


def apply() -> None:
    global _applied
    if _applied:
        return
    import torch
    from clipsai.diarize import pyannote as cp
    from clipsai.utils.pytorch import assert_compute_device_available, get_compute_device
    from pyannote.audio import Pipeline

    model = env("PYANNOTE_MODEL", "pyannote/speaker-diarization-community-1")

    def __init__(self, auth_token: str, device: str | None = None) -> None:
        device = device or get_compute_device()
        assert_compute_device_available(device)
        pipeline = Pipeline.from_pretrained(model, token=auth_token)
        if pipeline is None:
            raise SystemExit(
                f"Could not load {model}. Accept its terms on https://huggingface.co/{model} "
                "while logged in, and check PYANNOTE_AUTH_TOKEN in .env.")
        pipeline.to(torch.device(device))
        self.pipeline = _PipelineAdapter(pipeline)

    cp.PyannoteDiarizer.__init__ = __init__

    # ClipFinder embeds sentences with the English-only "all-roberta-large-v1".
    # Swap in a multilingual model so non-English videos split sensibly.
    from clipsai.clip import text_embedder as te
    from sentence_transformers import SentenceTransformer

    embed_model = env("CLIP_EMBED_MODEL", "paraphrase-multilingual-mpnet-base-v2")

    def _embedder_init(self) -> None:
        self._TextEmbedder__model = SentenceTransformer(embed_model)

    te.TextEmbedder.__init__ = _embedder_init

    # ClipsAI only accepts Whisper sizes up to large-v2; faster-whisper also has
    # large-v3 (better on non-English) and the faster large-v3-turbo.
    from clipsai.transcribe.transcriber import TranscriberConfigManager

    _orig_sizes = TranscriberConfigManager.get_valid_model_sizes

    def _sizes(self) -> list[str]:
        return list(_orig_sizes(self)) + ["large-v3", "large-v3-turbo", "turbo"]

    TranscriberConfigManager.get_valid_model_sizes = _sizes

    # ClipsAI only allows the 10 languages old WhisperX could align. Current
    # WhisperX has alignment models for many more (Indonesian included).
    from whisperx.alignment import DEFAULT_ALIGN_MODELS_HF, DEFAULT_ALIGN_MODELS_TORCH

    _orig_langs = TranscriberConfigManager.get_valid_languages

    def _langs(self) -> list[str]:
        return sorted(set(_orig_langs(self)) | set(DEFAULT_ALIGN_MODELS_TORCH)
                      | set(DEFAULT_ALIGN_MODELS_HF))

    TranscriberConfigManager.get_valid_languages = _langs
    _applied = True
