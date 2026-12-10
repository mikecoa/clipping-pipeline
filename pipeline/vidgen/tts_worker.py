"""Synthesize a JSON batch in the standalone VoxCPM2 environment."""

import contextlib
import json
from pathlib import Path
import re
import sys
import tempfile
import textwrap
from time import perf_counter


MODEL_ID = "openbmb/VoxCPM2"
CHUNK_LENGTH = 250
PAUSE_SECONDS = 0.18
SENTENCE_END = re.compile(r'(?:[.!?…]+["”’\')\]]*(?=\s|$)|[。！？]+)\s*')


def split_text(text):
    """Pack sentences into chunks, using word breaks for oversized sentences."""
    start = 0
    sentences = []
    for match in SENTENCE_END.finditer(text):
        sentences.append(text[start:match.end()].strip())
        start = match.end()
    if text[start:].strip():
        sentences.append(text[start:].strip())

    chunk = ""
    for sentence in sentences:
        for part in textwrap.wrap(sentence, width=CHUNK_LENGTH, break_on_hyphens=False):
            if chunk and len(chunk) + 1 + len(part) > CHUNK_LENGTH:
                yield chunk
                chunk = ""
            chunk = f"{chunk} {part}" if chunk else part
    if chunk:
        yield chunk


def trim_silence(audio, sample_rate, np):
    # Measure 10 ms windows and retain 40 ms of padding around the signal.
    window_size = sample_rate // 100
    padded = np.pad(audio, (0, -len(audio) % window_size))
    rms = np.sqrt(np.mean(padded.reshape(-1, window_size) ** 2, axis=1))
    audible = np.flatnonzero(rms > max(0.001, rms.max() * 0.01))
    if not audible.size:
        raise ValueError("VoxCPM2 generated silent audio")
    start = max(0, (int(audible[0]) - 4) * window_size)
    end = (int(audible[-1]) + 5) * window_size
    return audio[start:end]


def synthesize_item(model, item, np, soundfile, torch):
    text = item["text"].strip()
    voice = item["voice"].strip()
    if not text:
        raise ValueError("speech text is empty")
    reference = None
    if voice and not (voice.startswith("(") and voice.endswith(")")):
        reference = Path(voice)
        if reference.suffix.lower() != ".wav":
            raise ValueError("voice must be a parenthesized description or a reference WAV")
        if not reference.is_file():
            raise FileNotFoundError(f"reference WAV was not found: {reference}")
        voice = ""

    sample_rate = model.tts_model.sample_rate
    pause = np.zeros(round(sample_rate * PAUSE_SECONDS), dtype=np.float32)
    parts = []
    for chunk in split_text(text):
        # VoxCPM 2.0.3 uses Torch's RNG and does not accept a seed argument.
        torch.manual_seed(item["seed"])
        audio = model.generate(
            text=f"{voice}{chunk}",
            reference_wav_path=str(reference) if reference is not None else None,
            cfg_value=2.0,
            inference_timesteps=10,
        )
        audio = np.asarray(audio, dtype=np.float32)
        if audio.ndim != 1 or not audio.size or not np.isfinite(audio).all():
            raise ValueError("VoxCPM2 returned invalid mono audio")
        if parts:
            parts.append(pause)
        parts.append(trim_silence(audio, sample_rate, np))
    audio = np.concatenate(parts)

    out = Path(item["out"])
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=out.parent, suffix=".wav", delete=False) as temp:
        temp_path = Path(temp.name)
    try:
        soundfile.write(temp_path, audio, sample_rate, subtype="PCM_16")
        temp_path.replace(out)
    finally:
        temp_path.unlink(missing_ok=True)
    return len(audio) / sample_rate


def main():
    results = sys.stdout
    try:
        job = json.load(sys.stdin)
        items = job["items"]
        if not items:
            return 0

        # Library messages belong with progress, so stdout stays JSON-only.
        with contextlib.redirect_stdout(sys.stderr):
            print(f"Loading {MODEL_ID} for {job['language']} speech", flush=True)
            import numpy as np
            import soundfile
            import torch
            from voxcpm import VoxCPM

            # Windows uses eager inference without the Triton compile path.
            model = VoxCPM.from_pretrained(
                MODEL_ID, load_denoiser=False, optimize=False, device="cuda"
            )

            # VoxCPM2 infers the spoken language from the input text.
            for index, item in enumerate(items, 1):
                print(f"Generating item {index}/{len(items)}: {item['out']}", flush=True)
                start = perf_counter()
                try:
                    seconds = synthesize_item(model, item, np, soundfile, torch)
                except Exception as exc:
                    raise RuntimeError(f"item {index} ({item['out']}): {exc}") from exc
                print(f"Generated item {index}/{len(items)} in {perf_counter() - start:.3f} s", flush=True)
                print(json.dumps({"out": item["out"], "seconds": seconds}), file=results, flush=True)
    except Exception as exc:
        print(f"TTS error: {exc}", file=sys.stderr, flush=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
