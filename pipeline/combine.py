"""Join a video's finished clips into one video, in the order they happen.

Clips that overlap (two peaks close together) are trimmed so nothing plays
twice. The result is saved next to the exported clips as
"<date> <title> - all clips.mp4".

Usage:
    python -m pipeline.combine work/<video_id> [work/<video_id>_peak2 ...]
    python -m pipeline.run URL --peaks 5 --combine --skip-publish
"""
from __future__ import annotations

import argparse
import subprocess
from pathlib import Path

from .captions import encoder_args, find_ffmpeg
from .common import load_env, read_manifest
from .export import _video_id, _video_meta, library_root, safe_name


def _pieces(clips: list[dict]) -> list[tuple[str, float, float]]:
    """(file, trim from start, length) for each clip in video order, without overlaps."""
    pieces, last_end = [], float("-inf")
    for c in sorted(clips, key=lambda c: float(c.get("start_in_original", c["start"]))):
        length = float(c["end"]) - float(c["start"])
        start = float(c.get("start_in_original", c["start"]))
        skip = max(0.0, last_end - start)
        if skip >= length - 0.5:  # entirely inside the previous clip
            continue
        pieces.append((c["file"], skip, length - skip))
        last_end = max(last_end, start + length)
    return pieces


def join(pieces: list[tuple[str, float, float]], out: Path) -> None:
    inputs, graph, labels = [], [], ""
    for i, (file, skip, _) in enumerate(pieces):
        inputs += ["-i", str(Path(file).resolve())]
        graph.append(f"[{i}:v]trim=start={skip:.3f},setpts=PTS-STARTPTS,setsar=1[v{i}]")
        graph.append(f"[{i}:a]atrim=start={skip:.3f},asetpts=PTS-STARTPTS,"
                     f"aresample=44100,aformat=channel_layouts=stereo[a{i}]")
        labels += f"[v{i}][a{i}]"
    graph.append(f"{labels}concat=n={len(pieces)}:v=1:a=1[v][a]")
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.stem + ".part.mp4")
    cmd = [find_ffmpeg(), "-y", "-loglevel", "error", *inputs,
           "-filter_complex", ";".join(graph), "-map", "[v]", "-map", "[a]",
           *encoder_args(), "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(tmp)]
    subprocess.run(cmd, check=True)
    tmp.replace(out)


def combine(video_dirs: list[Path]) -> list[Path]:
    """One combined video per source video (peak sections of the same video join up)."""
    groups: dict[str, list[tuple[Path, dict, dict]]] = {}
    for d in video_dirs:
        d = Path(d).resolve()
        m = read_manifest(d)
        for c in m.get("clips", []):
            if Path(c.get("file", "")).exists():
                groups.setdefault(_video_id(m, d), []).append((d, m, c))
    made = []
    for vid, items in groups.items():
        d, m, _ = items[0]
        clips = [c for _, _, c in items]
        if len(clips) < 2:
            print(f"[combine] {vid}: only {len(clips)} clip, nothing to join")
            continue
        channel, date, title = _video_meta(m, d)
        exported = next((c["exported_file"] for c in clips if c.get("exported_file")), None)
        folder = (Path(exported).parent if exported else
                  library_root() / safe_name(channel, 60) / safe_name(f"{date} {title}", 100))
        out = folder / (safe_name(f"{date} {title}", 80) + " - all clips.mp4")
        pieces = _pieces(clips)
        total = sum(p[2] for p in pieces)
        print(f"[combine] joining {len(pieces)} clips ({total:.0f}s)", flush=True)
        join(pieces, out)
        try:
            print(f"[combine] {out.relative_to(library_root())}", flush=True)
        except ValueError:
            print(f"[combine] {out}", flush=True)
        made.append(out)
    return made


def main() -> None:
    load_env()
    ap = argparse.ArgumentParser()
    ap.add_argument("video_dirs", type=Path, nargs="+")
    combine(ap.parse_args().video_dirs)


if __name__ == "__main__":
    main()
