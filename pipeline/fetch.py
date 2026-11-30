"""Stage 1 — yt-dlp: download source videos as mp4 into work/<id>/source.mp4.

Usage:
    python -m pipeline.fetch URL [URL ...] [--max 5] [--after 20261101]

URL can be a single video, a playlist, or a channel. Already-downloaded
videos are skipped via work/downloaded.txt (yt-dlp's download archive).
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import yt_dlp

from .common import ARCHIVE, WORK, env, load_env, read_manifest, write_manifest


def build_opts(max_items: int | None, date_after: str | None) -> dict:
    opts: dict = {
        # Best mp4 video + m4a audio, falling back to best of anything; merged to mp4.
        "format": "bv*[ext=mp4][height<=1080]+ba[ext=m4a]/b[ext=mp4]/bv*+ba/b",
        # Prefer H.264: fastest to decode/cut, and OpenCV (used by ClipsAI) may not read AV1.
        "format_sort": ["vcodec:h264", "res:1080", "acodec:m4a"],
        "merge_output_format": "mp4",
        "outtmpl": str(WORK / "%(id)s" / "source.%(ext)s"),
        "download_archive": str(ARCHIVE),
        "writeinfojson": True,
        "ignoreerrors": True,      # one bad video shouldn't kill a channel run
        "match_filter": yt_dlp.utils.match_filter_func("!is_live & duration > 120"),
        "quiet": False,
        "noprogress": True,
    }
    if max_items:
        opts["playlistend"] = max_items
    if date_after:
        opts["daterange"] = yt_dlp.utils.DateRange(date_after)
    cookies_browser = env("YTDLP_COOKIES_FROM_BROWSER")
    if cookies_browser:
        opts["cookiesfrombrowser"] = (cookies_browser,)
    return opts


def _entries(info: dict | None):
    """Flatten playlist/channel results into individual video infos."""
    if not info:
        return
    if info.get("_type") in ("playlist", "multi_video") or "entries" in info:
        for e in info.get("entries") or []:
            yield from _entries(e)
    else:
        yield info


def fetch(urls: list[str], max_items: int | None = None, date_after: str | None = None) -> list[Path]:
    WORK.mkdir(parents=True, exist_ok=True)
    downloaded: list[Path] = []
    with yt_dlp.YoutubeDL(build_opts(max_items, date_after)) as ydl:
        for url in urls:
            info = ydl.extract_info(url, download=True)
            for video in _entries(info):
                reqs = video.get("requested_downloads") or []
                if not reqs or not reqs[0].get("filepath"):
                    continue  # skipped (archive / filter) or failed
                src = Path(reqs[0]["filepath"])
                video_dir = src.parent
                manifest = read_manifest(video_dir)
                manifest.update({
                    "id": video.get("id"),
                    "title": video.get("title"),
                    "uploader": video.get("uploader"),
                    "channel": video.get("channel") or video.get("uploader"),
                    "upload_date": video.get("upload_date"),
                    "source_url": video.get("webpage_url"),
                    "duration": video.get("duration"),
                    "source_file": str(src),
                    "clips": manifest.get("clips", []),
                })
                write_manifest(video_dir, manifest)
                downloaded.append(video_dir)
                print(f"[fetch] {video.get('id')}: {src}")
    return downloaded


def _hms(t: float) -> str:
    t = int(t)
    return f"{t // 3600}:{t % 3600 // 60:02d}:{t % 60:02d}"


def peak_sections(heatmap: list[dict], n: int, pad: float, duration: float) -> list[dict]:
    """Top-n "Most replayed" moments as download windows.

    YouTube's heatmap is ~100 equal bins. Take the hottest bins; a bin next to
    one already chosen extends that section instead of starting a new one.
    Each section is the bin(s) plus `pad` seconds either side, and remembers the
    centre of its hottest bin as the peak.
    """
    sections: list[dict] = []
    for b in sorted(heatmap, key=lambda b: -b["value"]):
        if len(sections) >= n:
            break
        s, e = float(b["start_time"]), float(b["end_time"])
        for sec in sections:
            if s <= sec["bin_end"] + 1 and e >= sec["bin_start"] - 1:  # touching/overlapping
                sec["bin_start"], sec["bin_end"] = min(sec["bin_start"], s), max(sec["bin_end"], e)
                break
        else:
            sections.append({"bin_start": s, "bin_end": e, "peak": (s + e) / 2, "value": b["value"]})
    for sec in sections:
        sec["start"] = max(0.0, sec["bin_start"] - pad)
        sec["end"] = min(duration, sec["bin_end"] + pad)
    return sections


def fetch_peaks(url: str, n: int, pad: float) -> list[Path]:
    """Download only the n most-replayed sections of one video."""
    WORK.mkdir(parents=True, exist_ok=True)
    opts = build_opts(None, None)
    opts.pop("download_archive")   # a section must not mark the whole video as done
    opts.pop("match_filter")
    with yt_dlp.YoutubeDL({**opts, "quiet": True}) as ydl:
        info = ydl.extract_info(url, download=False)
    heatmap = info.get("heatmap")
    if not heatmap:
        raise SystemExit("This video has no 'Most replayed' data (new or low-view videos "
                         "often don't). Run without --peaks to process the whole video.")
    sections = peak_sections(heatmap, n, pad, float(info["duration"]))
    vid = info["id"]
    dirs: list[Path] = []
    for k, sec in enumerate(sections, 1):
        video_dir = WORK / f"{vid}_peak{k}"
        if (video_dir / "source.mp4").exists():
            print(f"[fetch] peak {k} already downloaded")
            dirs.append(video_dir)
            continue
        print(f"[fetch] peak {k}: {_hms(sec['start'])}–{_hms(sec['end'])} "
              f"(replay score {sec['value']:.2f})")
        sec_opts = {
            **opts,
            "outtmpl": str(video_dir / "source.%(ext)s"),
            "writeinfojson": False,
            "download_ranges": yt_dlp.utils.download_range_func(None, [(sec["start"], sec["end"])]),
            "force_keyframes_at_cuts": True,  # exact cut points
        }
        with yt_dlp.YoutubeDL(sec_opts) as ydl:
            vinfo = ydl.extract_info(url, download=True)
        reqs = vinfo.get("requested_downloads") or []
        if not reqs or not reqs[0].get("filepath"):
            print(f"[fetch] peak {k} failed to download")
            continue
        write_manifest(video_dir, {
            "id": f"{vid}_peak{k}",
            "title": info.get("title"),
            "uploader": info.get("uploader"),
            "channel": info.get("channel") or info.get("uploader"),
            "upload_date": info.get("upload_date"),
            "source_url": f"{info.get('webpage_url')}&t={int(sec['peak'])}s",
            "duration": sec["end"] - sec["start"],
            "section_start": sec["start"],
            "section_end": sec["end"],
            "peak_center": sec["peak"] - sec["start"],   # seconds into this section
            "replay_score": sec["value"],
            "source_file": str(reqs[0]["filepath"]),
            "clips": [],
        })
        dirs.append(video_dir)
    return dirs


def main() -> None:
    load_env()
    ap = argparse.ArgumentParser()
    ap.add_argument("urls", nargs="+")
    ap.add_argument("--max", type=int, help="max items per playlist/channel")
    ap.add_argument("--after", help="only videos uploaded on/after YYYYMMDD")
    ap.add_argument("--peaks", type=int, help="only download the N most-replayed sections")
    ap.add_argument("--pad", type=float, default=float(env("PEAK_PAD_SECONDS", "30")))
    a = ap.parse_args()
    if a.peaks:
        dirs = [d for u in a.urls for d in fetch_peaks(u, a.peaks, a.pad)]
    else:
        dirs = fetch(a.urls, a.max, a.after)
    print(json.dumps([str(d) for d in dirs], indent=2))


if __name__ == "__main__":
    main()
