"""Transcribe a stream where the streamer and the game speak different languages
(TRANSCRIBE_LANG = streamer, GAME_LANG = game), e.g. an Indonesian streamer
playing an English game.

Two problems with plain WhisperX on these streams:
- Timing: WhisperX times words with one language's wav2vec2 model, and over a
  long segment mixing both languages it drifts by seconds. Here word times come
  from Whisper itself (faster-whisper word timestamps), which doesn't care
  which language a word is in.
- Text: with TRANSCRIBE_PROMPT, Whisper keeps English game lines English
  instead of translating them, but it sometimes skips the streamer's speech at
  the start of a chunk. Without the prompt it hears that speech but translates
  the game. So both passes run: the prompted one is the transcript, and the
  plain one only fills stretches where the prompted one heard nothing; a
  filled stretch whose audio is in GAME_LANG is transcribed again in it.

Speech windows come from WhisperX's pyannote VAD (faster-whisper's own Silero
VAD dropped the streamer's opening lines in tests). Whisper repetition loops
are cut to two copies, and stock hallucinations ("Terima kasih telah
menonton!") are dropped from the gap filler.

Returns the same ClipsAI Transcription as Transcriber.transcribe.
"""
from __future__ import annotations

import re
from datetime import datetime

from .common import env

SR = 16000
GAP = 2.0  # seconds without words in the prompted pass that the plain pass may fill
_HALLUCINATIONS = re.compile(r"terima kasih (telah|sudah) menonton|thanks? (you )?for watching|"
                             r"subtitles? by|jangan lupa (like|subscribe)", re.I)


def _norm(text: str) -> str:
    return re.sub(r"[^\w]", "", text.lower())


def _words(pipeline, audio, clips, lang, prompt, batch_size) -> list[dict]:
    segments, _ = pipeline.transcribe(audio, language=lang, batch_size=batch_size, word_timestamps=True,
                                      initial_prompt=prompt, vad_filter=False, clip_timestamps=clips)
    out = []
    for seg in segments:
        if seg.no_speech_prob > 0.6 or seg.avg_logprob < -1.0 or _HALLUCINATIONS.search(seg.text):
            continue
        for w in seg.words or []:
            if w.word.strip():
                out.append({"word": w.word.strip(), "start": float(w.start), "end": float(w.end)})
    return out


def _fill_runs(base: list[dict], extra: list[dict]) -> list[list[dict]]:
    """Runs of `extra` words that fall where `base` has a gap of GAP seconds or
    more. Each run must be 3+ words and must not repeat what `base` already has
    nearby (the plain pass often re-hears the same line with other times)."""
    edges = [float("-inf")] + [t for w in base for t in (w["start"], w["end"])] + [float("inf")]
    gaps = [(edges[i], edges[i + 1]) for i in range(0, len(edges) - 1, 2) if edges[i + 1] - edges[i] >= GAP]
    runs: list[list[dict]] = []
    for w in extra:
        gap = next((g for g in gaps if g[0] - 0.05 <= w["start"] and w["end"] <= g[1] + 0.05), None)
        if gap is None:
            continue
        if runs and runs[-1][0]["gap"] == gap:
            runs[-1].append({**w, "gap": gap})
        else:
            runs.append([{**w, "gap": gap}])
    fill = []
    for run in runs:
        if len(run) < 3:
            continue
        near = {_norm(w["word"]) for w in base
                if run[0]["start"] - 5 <= w["start"] <= run[-1]["end"] + 5}
        mine = [_norm(w["word"]) for w in run]
        if sum(x in near for x in mine) >= 0.5 * len(mine):
            continue
        fill.append([{k: v for k, v in w.items() if k != "gap"} for w in run])
    return fill


def _fill(whisper, audio, base, extra, main, game, batch_size) -> list[dict]:
    """Merge filler runs into `base`. The plain pass translates speech in the
    other language, so a run whose audio is in GAME_LANG is transcribed again
    in that language."""
    words = list(base)
    for run in _fill_runs(base, extra):
        for sent in _sentences(run) if game else [run]:  # a run can switch language
            if game:
                a, b = max(0.0, sent[0]["start"] - 0.2), sent[-1]["end"] + 0.2
                piece = audio[int(a * SR):int(b * SR)]
                _, _, probs = whisper.model.detect_language(audio=piece)
                p = dict(probs)
                if p.get(game, 0) > p.get(main, 0):
                    redo = _words(whisper, piece, [{"start": 0.0, "end": b - a}], game, None, batch_size)
                    sent = [{**w, "start": w["start"] + a, "end": w["end"] + a} for w in redo]
            words += sent
    return sorted(words, key=lambda w: w["start"])


def _sentences(words: list[dict]) -> list[list[dict]]:
    out, cur = [], []
    for i, w in enumerate(words):
        cur.append(w)
        if w["word"].rstrip('"\'').endswith((".", "!", "?")) or i == len(words) - 1:
            out.append(cur)
            cur = []
    return out


def _drop_loops(words: list[dict], max_repeat: int = 2) -> list[dict]:
    """Keep at most `max_repeat` identical sentences in a row."""
    out, sentence, prev, run = [], [], None, 0
    for i, w in enumerate(words):
        sentence.append(w)
        if w["word"].rstrip('"\'').endswith((".", "!", "?")) or i == len(words) - 1:
            key = _norm(" ".join(x["word"] for x in sentence))
            run = run + 1 if key and key == prev else 1
            prev = key
            if run <= max_repeat:
                out += sentence
            sentence = []
    return out


def _recover_gaps(whisper, audio, clips: list[dict], words: list[dict],
                  lang: str | None, batch_size: int) -> list[dict]:
    """Retry long VAD speech stretches that a long Whisper window omitted.

    Japanese collab audio can make a 30-second Whisper window return only its
    final utterance. Shorter windows recover speech at the beginning without
    shifting the timestamps of words already recognized.
    """
    extra = []
    for clip in clips:
        a, b = float(clip["start"]), float(clip["end"])
        covered = sorted((max(a, w["start"]), min(b, w["end"])) for w in words
                         if w["end"] > a and w["start"] < b)
        gaps, edge = [], a
        for start, end in covered:
            if start - edge >= 3.0:
                gaps.append((edge, start))
            edge = max(edge, end)
        if b - edge >= 3.0:
            gaps.append((edge, b))
        for lo, hi in gaps:
            while hi - lo >= 3.0:
                stop = min(lo + 7.0, hi)
                recovered = _words(whisper, audio, [{"start": lo, "end": stop}],
                                   lang, None, batch_size)
                extra.extend(w for w in recovered if lo <= w["start"] < stop
                             and not any(abs(w["start"] - x["start"]) < .25 for x in words))
                lo = stop
    return sorted(words + extra, key=lambda w: w["start"])


def transcribe(transcriber, audio_path: str, main: str | None, game: str | None, batch_size: int,
               use_prompt: bool = True):
    """Also used for videos in another language than your usual one (use_prompt
    False, main None = detect): Whisper's own word times stay in sync where the
    WhisperX aligner drifts (Japanese: seconds off, see clip.py)."""
    import torch
    import whisperx
    from clipsai.transcribe.exceptions import NoSpeechError
    from clipsai.transcribe.transcription import Transcription
    from faster_whisper import BatchedInferencePipeline
    from whisperx.vads.pyannote import Pyannote

    pipe = transcriber._model  # WhisperX pipeline: its VAD and its faster-whisper model
    audio = whisperx.load_audio(audio_path)
    vad = pipe.vad_model({"waveform": torch.from_numpy(audio).unsqueeze(0), "sample_rate": SR})
    clips = [{"start": c["start"], "end": c["end"]}
             for c in Pyannote.merge_chunks(vad, 30, onset=0.5, offset=0.363)]
    if not clips:
        raise NoSpeechError(f"Media file '{audio_path}' contains no active speech.")
    whisper = BatchedInferencePipeline(pipe.model)

    prompt = (env("TRANSCRIBE_PROMPT") or None) if use_prompt else None
    words = _words(whisper, audio, clips, main, prompt, batch_size)
    if prompt:
        plain = _words(whisper, audio, clips, main, None, batch_size)
        words = _fill(whisper, audio, words, plain, main, game, batch_size)
    else:
        words = _recover_gaps(whisper, audio, clips, words, main, batch_size)
    words = _drop_loops(words)
    if not words:
        raise NoSpeechError(f"Media file '{audio_path}' contains no active speech.")

    # ClipsAI builds words/sentences from per-character info; give every char of
    # a word that word's times, and single spaces (no times) between words.
    char_info = []
    for w in words:
        if char_info:
            char_info.append({"char": " ", "start_time": None, "end_time": None, "speaker": None})
        for ch in w["word"]:
            char_info.append({"char": ch, "start_time": w["start"], "end_time": w["end"], "speaker": None})
    return Transcription({
        "source_software": "faster-whisper",
        "time_created": datetime.now(),
        "language": main or "auto",
        "num_speakers": None,
        "char_info": char_info,
    })
