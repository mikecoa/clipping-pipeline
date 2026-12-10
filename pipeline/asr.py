"""Which speech-to-text model transcribes the clips, and what each one supports.

TRANSCRIBE_ENGINE (or the app's "Transcription" choice):
- whisper: WhisperX with WHISPER_MODEL (large-v3 on an NVIDIA GPU). About 99 languages,
  Indonesian included, and TRANSCRIBE_PROMPT / GAME_LANG for mixed-language streams.
- cohere: Cohere Transcribe 2.0 (CohereLabs/cohere-transcribe-2.0, 2B, Apache 2.0),
  more accurate on the languages it was trained on, but only 14 of them and no
  Indonesian; no prompt either. Word times come from its own alignment heads (10 ms).

Both give the same ClipsAI Transcription, so everything after (clip picking,
captions, the streamer's voice) works the same.
"""
from __future__ import annotations

from datetime import datetime

import numpy as np

from .common import env

COHERE_MODEL = "CohereLabs/cohere-transcribe-2.0"
COHERE_LANGS = {"ar": "Arabic", "de": "German", "el": "Greek", "en": "English", "es": "Spanish",
                "fr": "French", "it": "Italian", "ja": "Japanese", "ko": "Korean", "nl": "Dutch",
                "pl": "Polish", "pt": "Portuguese", "vi": "Vietnamese", "zh": "Chinese (Mandarin)"}
ENGINES = {
    "whisper": {"label": "Whisper large-v3 (WhisperX)",
                "languages": "About 99 languages, Indonesian included. Mixed-language streams work "
                             "best with TRANSCRIBE_PROMPT and GAME_LANG.",
                "codes": None},  # None = every language
    "cohere": {"label": "Cohere Transcribe 2.0",
               "languages": "Only 14 languages: " + ", ".join(COHERE_LANGS.values())
                            + ". No Indonesian. No prompt, so mixed-language speech is less reliable.",
               "codes": sorted(COHERE_LANGS)},
}
SR = 16000
PIECE = 30.0  # seconds per piece (the model splits anything over 35 s itself)


def engine() -> str:
    name = (env("TRANSCRIBE_ENGINE", "whisper") or "whisper").lower()
    return name if name in ENGINES else "whisper"


def supports(name: str, lang: str | None) -> bool:
    codes = ENGINES[name]["codes"]
    return codes is None or not lang or lang in codes


def _pieces(audio: np.ndarray) -> list[tuple[int, int]]:
    """Cut the audio into pieces of at most PIECE seconds, each cut at the quietest
    0.1 s in its last 10 seconds, so no word is split in two."""
    hop = SR // 10
    frames = len(audio) // hop
    rms = np.sqrt(np.mean(audio[: frames * hop].reshape(frames, hop) ** 2, axis=1)) if frames else np.zeros(0)
    out, start = [], 0
    while start < len(audio):
        end = start + int(PIECE * SR)
        if end >= len(audio):
            out.append((start, len(audio)))
            break
        lo, hi = (start + int((PIECE - 10) * SR)) // hop, end // hop
        cut = (lo + int(np.argmin(rms[lo:hi]))) * hop if hi > lo else end
        out.append((start, cut))
        start = cut
    return out


_loaded: dict = {}


def _cohere():
    if "model" not in _loaded:
        import torch
        from transformers import AutoModelForSpeechSeq2Seq, AutoProcessor
        device = env("CLIPSAI_DEVICE") or ("cuda" if torch.cuda.is_available() else "cpu")
        dtype = torch.bfloat16 if device == "cuda" else torch.float32
        print(f"[clip] loading {COHERE_MODEL} on {'GPU' if device == 'cuda' else 'CPU'} (downloads ~4 GB the first time)")
        _loaded["processor"] = AutoProcessor.from_pretrained(COHERE_MODEL)
        _loaded["model"] = AutoModelForSpeechSeq2Seq.from_pretrained(COHERE_MODEL, dtype=dtype).to(device).eval()
    return _loaded["processor"], _loaded["model"]


def cohere_words(audio: np.ndarray, lang: str | None, log=print) -> list[dict]:
    """[{word, start, end}] for 16 kHz mono audio, with Cohere Transcribe 2.0."""
    import torch
    processor, model = _cohere()
    if lang and lang not in COHERE_LANGS:
        log(f"[clip] WARNING: Cohere Transcribe 2.0 doesn't support '{lang}', so it guesses the "
            "language and the captions will be poor. Use Whisper for this video.")
        lang = None
    pieces = [p for p in _pieces(audio) if p[1] - p[0] > SR // 4]
    batch = int(env("COHERE_BATCH_SIZE", "8"))
    words: list[dict] = []
    for b in range(0, len(pieces), batch):
        group = pieces[b:b + batch]
        log(f"[clip] Cohere Transcribe: {min(b + batch, len(pieces))} of {len(pieces)} pieces")
        inputs = processor.apply_transcription_request([audio[s:e] for s, e in group], language=lang)
        inputs = inputs.to(model.device, dtype=model.dtype)
        with torch.inference_mode():
            out = model.generate(**inputs, return_alignment_logits=True, max_new_tokens=448)
        texts = processor.decode(out.sequences, skip_special_tokens=True)
        texts = [texts] if isinstance(texts, str) else texts
        timed = processor.align_word_timestamps(texts, out.alignment_logits, inputs["attention_mask"],
                                                language=lang)
        timed = [timed] if isinstance(timed, dict) else timed
        for (s, _), row in zip(group, timed):
            offset = s / SR
            for w in row["chunks"]:
                text = w["text"].strip()
                if text:
                    words.append({"word": text, "start": round(w["timestamp"][0] + offset, 3),
                                  "end": round(w["timestamp"][1] + offset, 3)})
    return words


def to_transcription(words: list[dict], lang: str | None, software: str):
    """A ClipsAI Transcription from timed words (every character of a word gets
    that word's times, with untimed single spaces between words)."""
    from clipsai.transcribe.transcription import Transcription
    char_info = []
    for w in words:
        if char_info:
            char_info.append({"char": " ", "start_time": None, "end_time": None, "speaker": None})
        for ch in w["word"]:
            char_info.append({"char": ch, "start_time": w["start"], "end_time": w["end"], "speaker": None})
    return Transcription({"source_software": software, "time_created": datetime.now(),
                          "language": lang or "auto", "num_speakers": None, "char_info": char_info})


def cohere_transcribe(audio_path: str, lang: str | None):
    import whisperx
    from clipsai.transcribe.exceptions import NoSpeechError
    words = cohere_words(whisperx.load_audio(audio_path), lang)
    if not words:
        raise NoSpeechError(f"Media file '{audio_path}' contains no active speech.")
    return to_transcription(words, lang, "cohere-transcribe-2.0")
