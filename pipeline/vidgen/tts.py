"""Run VoxCPM2 in its independent Python environment."""

import json
import math
import subprocess
from collections import deque
from contextlib import suppress
from pathlib import Path
from threading import Thread

from pipeline.common import env


DEFAULT_PYTHON = r"C:\Users\user\ComfyUI\tts-venv\Scripts\python.exe"
WORKER = Path(__file__).with_name("tts_worker.py")


def python_path() -> Path:
    return Path(env("VIDGEN_TTS_PYTHON") or DEFAULT_PYTHON)


def available() -> tuple[bool, str]:
    """Check that the worker and its configured interpreter are present."""
    interpreter = python_path()
    if not interpreter.is_file():
        return False, f"TTS Python was not found at {interpreter}. Set VIDGEN_TTS_PYTHON."
    if not WORKER.is_file():
        return False, f"TTS worker was not found at {WORKER}."
    return True, ""


def synthesize_many(items, language="id", log=print) -> list[float]:
    """Synthesize a batch of text, voice, out, and seed mappings in input order."""
    batch = [
        {
            "text": item["text"],
            "voice": str(item.get("voice") or ""),
            "out": str(item["out"]),
            "seed": item.get("seed", 0),
        }
        for item in items
    ]
    if not batch:
        return []
    ready, reason = available()
    if not ready:
        raise RuntimeError(reason)

    job = json.dumps({"items": batch, "language": language}, ensure_ascii=False)
    diagnostics = deque(maxlen=5)
    log_errors = []

    def forward_progress(stream):
        for line in stream:
            message = line.strip()
            if message:
                diagnostics.append(message)
                if not log_errors:
                    try:
                        log(f"[tts] {message}")
                    except Exception as exc:
                        log_errors.append(exc)

    try:
        process = subprocess.Popen(
            [str(python_path()), "-u", "-X", "utf8", str(WORKER)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            encoding="utf-8",
            errors="replace",
        )
    except OSError as exc:
        raise RuntimeError(f"Could not start the TTS worker: {exc}") from exc

    with process:
        progress = Thread(target=forward_progress, args=(process.stderr,))
        progress.start()
        try:
            try:
                process.stdin.write(job)
            except BrokenPipeError:
                # The worker may exit before it can read the job. Report its error below.
                pass
            finally:
                with suppress(BrokenPipeError):
                    process.stdin.close()
            stdout = process.stdout.read()
            exit_code = process.wait()
        finally:
            if process.poll() is None:
                process.kill()
            progress.join()
    if exit_code:
        detail = "\n".join(diagnostics) or "No diagnostic output."
        raise RuntimeError(f"TTS worker failed (exit {exit_code}): {detail}")
    if log_errors:
        raise log_errors[0]

    durations = []
    try:
        rows = [json.loads(line) for line in stdout.splitlines() if line.strip()]
        if len(rows) != len(batch):
            raise ValueError(f"expected {len(batch)} results, received {len(rows)}")
        for item, row in zip(batch, rows):
            seconds = row["seconds"]
            if row["out"] != item["out"]:
                raise ValueError(f"unexpected output path for {item['out']}")
            if type(seconds) not in (int, float) or not math.isfinite(seconds) or seconds <= 0:
                raise ValueError(f"invalid duration for {item['out']}")
            durations.append(float(seconds))
    except (ValueError, KeyError, TypeError, OverflowError) as exc:
        raise RuntimeError(f"Invalid TTS worker response: {exc}") from exc
    return durations


def synthesize(text, voice, out_wav, language="id", seed=0) -> float:
    return synthesize_many(
        [{"text": text, "voice": voice, "out": out_wav, "seed": seed}],
        language=language,
    )[0]
