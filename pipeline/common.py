"""Shared paths, config and manifest helpers for the clipping pipeline."""
from __future__ import annotations

import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORK = ROOT / "work"          # work/<video_id>/source.mp4, clips/, manifest.json
ARCHIVE = ROOT / "work" / "downloaded.txt"  # yt-dlp download archive


def load_env(path: Path = ROOT / ".env") -> None:
    """Tiny .env loader so we don't need python-dotenv."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))
    # Model downloads (Whisper, alignment, embeddings) are faster when authenticated;
    # the Hugging Face token used for pyannote works for these too.
    if os.environ.get("PYANNOTE_AUTH_TOKEN") and not os.environ.get("HF_TOKEN"):
        os.environ["HF_TOKEN"] = os.environ["PYANNOTE_AUTH_TOKEN"]


def env(key: str, default: str | None = None, required: bool = False) -> str | None:
    value = os.environ.get(key, default)
    if required and not value:
        raise SystemExit(f"Missing required setting {key} (put it in .env)")
    return value


def manifest_path(video_dir: Path) -> Path:
    return video_dir / "manifest.json"


def read_manifest(video_dir: Path) -> dict:
    p = manifest_path(video_dir)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def write_manifest(video_dir: Path, data: dict) -> None:
    manifest_path(video_dir).write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
