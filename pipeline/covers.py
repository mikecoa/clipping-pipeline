"""Cover images for finished clips: a frame where the streamer reacts loudest,
with the clip's title drawn in the same title style the clips use.

Frames come from a quick scan of the clip's audio (no AI): the loudest
half-seconds, at least MIN_GAP seconds apart, after the opening title. Candidates
are saved in work/_covers/; the chosen one is <clip>.jpg there and goes to
Telegram with the clip as a document, so it keeps its full quality.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
from contextlib import contextmanager
from pathlib import Path

from .common import WORK

WINDOW = 0.5     # seconds of audio per loudness reading
MIN_GAP = 2.5    # seconds between two candidate frames
SKIP = 3.5       # the burned-in title covers the opening seconds; look after it
RATE = 8000


def folder() -> Path:
    return WORK / "_covers"


def _name(clip_id: str) -> str:
    # clip ids are like <video id>@<seconds>[j...]; a hash keeps file names plain
    return hashlib.sha1(clip_id.encode()).hexdigest()[:16]


def chosen(clip_id: str) -> Path | None:
    path = folder() / f"{_name(clip_id)}.jpg"
    return path if path.is_file() else None


def candidate(clip_id: str, k: int) -> Path:
    return folder() / f"{_name(clip_id)}-{k}.jpg"


def loud_moments(clip: Path, n: int = 3) -> list[float]:
    """Times (s) of the n loudest half-seconds, MIN_GAP apart, after SKIP."""
    import numpy as np

    from .captions import find_ffmpeg
    raw = subprocess.run([find_ffmpeg(), "-loglevel", "error", "-i", str(clip), "-vn", "-ac", "1",
                          "-ar", str(RATE), "-f", "s16le", "-"], capture_output=True, check=True).stdout
    samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32)
    step = int(RATE * WINDOW)
    count = len(samples) // step
    duration = len(samples) / RATE
    if count == 0:
        return [min(1.0, duration / 2)]
    rms = np.sqrt((samples[:count * step].reshape(count, step) ** 2).mean(axis=1))
    start = min(int(SKIP / WINDOW), max(0, count - 1))
    picks: list[float] = []
    for i in np.argsort(-rms[start:]) + start:
        # a frame just after the shout: the face is still reacting, the mouth less blurred
        t = min(duration - 0.1, (i + 1) * WINDOW)
        if all(abs(t - p) >= MIN_GAP for p in picks):
            picks.append(round(float(t), 2))
        if len(picks) == n:
            break
    return picks or [min(SKIP, duration / 2)]


@contextmanager
def title_look(look: dict | None):
    """Use the app's chosen title font, background and design for this cover."""
    keys = {"title_font": "TITLE_FONT", "title_background": "TITLE_BACKGROUND", "title_design": "TITLE_DESIGN"}
    old = {v: os.environ.get(v) for v in keys.values()}
    try:
        for k, v in keys.items():
            if look and look.get(k):
                os.environ[v] = str(look[k])
        yield
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def _size(clip: Path) -> tuple[int, int]:
    """(width, height) of a video, (1080, 1920) if it can't be read."""
    import shutil
    from .captions import find_ffmpeg
    probe = shutil.which("ffprobe") or str(Path(find_ffmpeg()).with_name("ffprobe"))
    try:
        r = subprocess.run([probe, "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
                            "-of", "csv=p=0:s=x", str(clip)], capture_output=True, text=True, timeout=30)
        w, h = (int(v) for v in r.stdout.strip().split("x")[:2])
        return w, h
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return 1080, 1920


def render(clip: Path, at: float, title: str, out: Path, look: dict | None = None) -> Path:
    """One frame of the clip at `at` seconds with the title on it, as a JPEG."""
    from .captions import find_ffmpeg, frame, frame_of_size, title_dialogue, title_style
    out.parent.mkdir(parents=True, exist_ok=True)
    layout = frame_of_size(*_size(clip))  # a landscape clip gets a 16:9 cover (a YouTube thumbnail)
    W, H = frame(layout)["w"], frame(layout)["h"]  # noqa: N806
    vf = f"scale={W}:{H}:force_original_aspect_ratio=decrease,pad={W}:{H}:(ow-iw)/2:(oh-ih)/2"
    ass = None
    if title.strip():
        with title_look(look):
            # the title's pop-in has finished one second in: the frame is stamped at 1 s
            events = title_dialogue(title, start=0.0, seconds=30.0, layout=layout)
            header = ("[Script Info]\nScriptType: v4.00+\n"
                      f"PlayResX: {W}\nPlayResY: {H}\nWrapStyle: 0\nScaledBorderAndShadow: yes\n\n"
                      "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, "
                      "OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, "
                      "Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
                      f"{title_style()}\n\n[Events]\n"
                      "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n")
        ass = out.with_suffix(".ass")
        ass.write_text(header + events + "\n", encoding="utf-8")
        # run inside the folder with a bare file name: the subtitles filter dislikes : and spaces
        vf += f",setpts=PTS-STARTPTS+1/TB,subtitles={ass.name}"
    try:
        subprocess.run([find_ffmpeg(), "-y", "-loglevel", "error", "-ss", f"{at:.2f}", "-i", str(clip.resolve()),
                        "-frames:v", "1", "-vf", vf, "-q:v", "3", str(out.resolve())],
                       check=True, cwd=out.parent, capture_output=True)
    finally:
        if ass:
            ass.unlink(missing_ok=True)
    return out


def make_candidates(clip_id: str, clip: Path, title: str, look: dict | None = None, n: int = 3) -> list[dict]:
    """Render the n candidate covers; [{k, time}] loudest first."""
    out = []
    for k, t in enumerate(loud_moments(clip, n)):
        render(clip, t, title, candidate(clip_id, k), look)
        out.append({"k": k, "time": t})
    return out


def choose(clip_id: str, k: int) -> Path:
    src = candidate(clip_id, k)
    if not src.is_file():
        raise ValueError("That cover isn't there any more. Make the covers again.")
    dest = folder() / f"{_name(clip_id)}.jpg"
    shutil.copyfile(src, dest)
    return dest


def clear(clip_id: str) -> None:
    (folder() / f"{_name(clip_id)}.jpg").unlink(missing_ok=True)


def best_cover(clip_id: str, clip: Path, title: str, look: dict | None = None) -> Path:
    """The chosen cover, or one made now from the loudest moment."""
    path = chosen(clip_id)
    if path:
        return path
    dest = folder() / f"{_name(clip_id)}-auto.jpg"
    return render(clip, loud_moments(clip, 1)[0], title, dest, look)
