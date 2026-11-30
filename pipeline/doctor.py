"""Check this machine is ready to run the pipeline (Mac or Windows).

Usage:
    python -m pipeline.doctor           # quick checks
    python -m pipeline.doctor --gpu     # also transcribe with a tiny Whisper model on the GPU

Prints one line per check: OK / WARN / FAIL, with the fix for anything wrong.
"""
from __future__ import annotations

import argparse
import importlib
import platform
import shutil
import subprocess
import sys

from .common import env, load_env

results: list[tuple[str, str, str]] = []


def check(name: str, status: str, detail: str = "") -> None:
    results.append((status, name, detail))
    print(f"{status:4}  {name}{' — ' + detail if detail else ''}", flush=True)


def main() -> None:
    load_env()
    ap = argparse.ArgumentParser()
    ap.add_argument("--gpu", action="store_true", help="run a tiny Whisper model on CUDA as a real test")
    a = ap.parse_args()
    win = sys.platform == "win32"

    print(f"Python {platform.python_version()} on {platform.system()} {platform.machine()}\n")
    if sys.version_info < (3, 11):
        check("Python version", "FAIL", "need 3.11+")

    # --- external tools ---
    from .captions import encoder_args, find_ffmpeg
    try:
        ff = find_ffmpeg()
        check("ffmpeg with captions (libass)", "OK", ff)
    except SystemExit:
        fix = "winget install Gyan.FFmpeg" if win else "brew install ffmpeg-full"
        check("ffmpeg with captions (libass)", "FAIL", f"fix: {fix}")
        ff = None
    on_path = shutil.which("ffmpeg")
    check("ffmpeg on PATH (used by ClipsAI)", "OK" if on_path else "FAIL",
          on_path or "install ffmpeg, then open a new terminal so PATH updates")
    if ff:
        check("video encoder", "OK", encoder_args()[1])
    check("deno (YouTube JS challenges)", "OK" if shutil.which("deno") else "WARN",
          "" if shutil.which("deno") else
          f"fix: {'winget install DenoLand.Deno' if win else 'brew install deno'}")

    # --- python packages ---
    for mod in ("yt_dlp", "requests", "torch", "torchaudio", "whisperx", "pyannote.audio", "clipsai"):
        try:
            m = importlib.import_module(mod)
            check(f"import {mod}", "OK", str(getattr(m, "__version__", "")))
        except Exception as e:  # noqa: BLE001
            check(f"import {mod}", "FAIL", f"{type(e).__name__}: {str(e)[:160]}")
    try:
        import magic
        magic.from_buffer(b"\x00\x00\x00\x18ftypmp42", mime=True)
        check("libmagic (file type detection)", "OK")
    except Exception as e:  # noqa: BLE001
        fix = ("pip uninstall -y python-magic python-magic-bin && pip install python-magic-bin"
               if win else "brew install libmagic")
        check("libmagic (file type detection)", "FAIL", f"{e!s:.100} — fix: {fix}")

    # --- GPU ---
    try:
        import torch
        if torch.cuda.is_available():
            name = torch.cuda.get_device_name(0)
            cap = torch.cuda.get_device_capability(0)
            arch = f"sm_{cap[0]}{cap[1]}"
            built = torch.cuda.get_arch_list()
            ok = arch in built or any(a.startswith("compute_") for a in built)
            check("CUDA GPU (PyTorch)", "OK" if ok else "FAIL",
                  f"{name}, {arch}, torch CUDA {torch.version.cuda}"
                  + ("" if ok else f" — this torch build lacks {arch}; install the cu128 build "
                                   "(see requirements-windows.txt)"))
            x = torch.ones(1024, device="cuda") * 2  # real kernel launch
            check("CUDA kernel test", "OK" if float(x.sum()) == 2048 else "FAIL")
        elif win:
            check("CUDA GPU (PyTorch)", "FAIL",
                  "torch can't see the GPU — CPU-only torch installed? Reinstall with "
                  "requirements-windows.txt; update the NVIDIA driver")
        else:
            check("CUDA GPU (PyTorch)", "WARN", "no NVIDIA GPU; transcription runs on CPU (slow)")
    except Exception as e:  # noqa: BLE001
        check("CUDA GPU (PyTorch)", "FAIL", f"{e!s:.160}")

    try:
        import ctranslate2
        n = ctranslate2.get_cuda_device_count()
        check("CUDA for Whisper (CTranslate2)", "OK" if n else ("FAIL" if win else "WARN"),
              f"{n} device(s), ctranslate2 {ctranslate2.__version__}")
    except Exception as e:  # noqa: BLE001
        check("CUDA for Whisper (CTranslate2)", "FAIL", f"{e!s:.160}")

    if a.gpu:
        try:
            import numpy as np
            import torch  # loads cuDNN/cuBLAS DLLs that CTranslate2 needs on Windows
            from faster_whisper import WhisperModel
            model = WhisperModel("tiny", device="cuda", compute_type="float16")
            # loading alone doesn't launch kernels; decode 2 s of silence so cuDNN/cuBLAS really run
            segments, _ = model.transcribe(np.zeros(32000, dtype=np.float32), language="en", beam_size=1)
            list(segments)
            check("Whisper on GPU (tiny model, real inference)", "OK")
        except Exception as e:  # noqa: BLE001
            check("Whisper on GPU (tiny model, real inference)", "FAIL",
                  f"{e!s:.200} — fallback: set CLIPSAI_DEVICE=cpu in .env "
                  "(see README, Windows troubleshooting)")

    # --- settings ---
    layout = env("LAYOUT", "split")
    if layout == "track":
        check("PYANNOTE_AUTH_TOKEN", "OK" if env("PYANNOTE_AUTH_TOKEN") else "FAIL",
              "" if env("PYANNOTE_AUTH_TOKEN") else "needed for LAYOUT=track")
    check("POSTIZ_API_KEY", "OK" if env("POSTIZ_API_KEY") else "WARN",
          "" if env("POSTIZ_API_KEY") else "only needed for publishing")
    from .export import library_root
    check("clips library", "OK", str(library_root()))

    fails = [r for r in results if r[0] == "FAIL"]
    print(f"\n{len(results) - len(fails)}/{len(results)} checks passed"
          + (f"; fix the {len(fails)} FAIL line(s) above." if fails else ". Ready."))
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
