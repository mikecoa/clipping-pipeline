"""Stage 1 — yt-dlp: download source videos as mp4 into work/<id>/source.mp4.

Usage:
    python -m pipeline.fetch URL [URL ...] [--max 5] [--after 20261101]

URL can be a single video, a playlist, or a channel. Already-downloaded
videos are skipped via work/downloaded.txt (yt-dlp's download archive).
"""
from __future__ import annotations

import argparse
import json
import re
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
    # Your YouTube sign-in, for age-restricted (and members-only) videos: a
    # cookies.txt you export (YTDLP_COOKIES, default youtube_cookies.txt in the
    # project folder), or cookies read from a browser (YTDLP_COOKIES_FROM_BROWSER).
    cookie_file = cookies_file()
    if cookie_file:
        opts["cookiefile"] = str(cookie_file)
    cookies_browser = env("YTDLP_COOKIES_FROM_BROWSER")
    if cookies_browser and not cookie_file:
        opts["cookiesfrombrowser"] = (cookies_browser,)
    return opts


def cookies_file() -> Path | None:
    """The exported YouTube cookies file, if there is one."""
    path = Path(env("YTDLP_COOKIES") or WORK.parent / "youtube_cookies.txt").expanduser()
    return path if path.is_file() and path.stat().st_size > 0 else None


SIGN_IN_HELP = ("Export your YouTube cookies to youtube_cookies.txt in the project folder "
                "(see README: Age-restricted videos), then try again.")


def explain(error: Exception | str) -> str:
    """YouTube's reason a video can't be read, in plain words."""
    msg = str(error)
    low = msg.lower()
    signed_in = bool(cookies_file() or env("YTDLP_COOKIES_FROM_BROWSER"))
    if "confirm your age" in low or "age-restricted" in low or "inappropriate for some users" in low:
        return ("This video is age-restricted: YouTube only shows it to a signed-in adult account. " +
                ("Your saved YouTube sign-in didn't work (it may have expired): export the cookies again."
                 if signed_in else SIGN_IN_HELP))
    if "sign in to confirm you" in low and "bot" in low:
        return ("YouTube is asking to confirm you're not a bot. " +
                ("Export fresh cookies and try again." if signed_in else SIGN_IN_HELP))
    if "members-only" in low or "join this channel" in low:
        return "This video is for channel members only: export cookies from an account that's a member."
    if "private video" in low:
        return "This video is private."
    if "unavailable" in low or "not available" in low:
        return "This video isn't available (removed, blocked in your country, or the link is wrong)."
    if "could not copy chrome cookie" in low or "failed to decrypt" in low or "cookie database" in low:
        return ("Couldn't read the browser's cookies (Chrome locks and encrypts them). "
                "Leave YTDLP_COOKIES_FROM_BROWSER empty and use youtube_cookies.txt instead.")
    return msg.removeprefix("ERROR: ").split("\n")[0]


def probe(url: str) -> dict:
    """The video's details (no download), or a RuntimeError saying why YouTube refused."""
    class _Quiet:  # the error comes back as an exception; don't also print it
        def debug(self, msg): pass
        def warning(self, msg): pass
        def error(self, msg): pass

    opts = {**_section_opts(), "quiet": True, "no_warnings": True, "ignoreerrors": False,
            "logger": _Quiet()}
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
    except Exception as e:  # yt-dlp DownloadError / cookie errors
        raise RuntimeError(explain(e)) from None
    if not info:
        raise RuntimeError("YouTube returned nothing for this link.")
    return info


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


def parse_time(text: str) -> float:
    """'1:47:36', '47:36', '95' or '95.5' -> seconds."""
    secs = 0.0
    for part in text.strip().split(":"):
        secs = secs * 60 + float(part)
    return secs


def parse_ranges(spec: str) -> list[tuple[float, float, float | None]]:
    """'1:47:36-1:48:30, 1:46:40-1:52:32@1:48:23' ->
    [(6456.0, 6510.0, None), (6400.0, 6752.0, 6503.0)]

    start-end is clipped exactly. start-end@peak lets the AI pick the best
    sentence-bounded clip in that range, closest to the peak (like Most replayed);
    a bare @ uses the middle of the range."""
    ranges = []
    for item in re.split(r"[,;\n]+", spec):
        if not item.strip():
            continue
        start, sep, rest = item.partition("-")
        if not sep:
            raise SystemExit(f"Bad time range {item.strip()!r}: use start-end, e.g. 1:47:36-1:48:30")
        end, at, peak = rest.partition("@")
        try:
            s, e = parse_time(start), parse_time(end)
            p = (parse_time(peak) if peak.strip() else (s + e) / 2) if at else None
        except ValueError:
            raise SystemExit(f"Bad time range {item.strip()!r}: times look like 1:47:36")
        if e <= s:
            raise SystemExit(f"Bad time range {item.strip()!r}: end is before start")
        if p is not None and not s <= p <= e:
            raise SystemExit(f"Bad time range {item.strip()!r}: the peak is outside the range")
        ranges.append((s, e, p))
    return ranges


def _section_opts() -> dict:
    opts = build_opts(None, None)
    opts.pop("download_archive")   # a section must not mark the whole video as done
    opts.pop("match_filter")
    return opts


def _download_section(url: str, info: dict, opts: dict, video_dir: Path,
                      label: str, start: float, end: float, extra: dict) -> Path | None:
    """Download start..end of the video into video_dir and write its manifest."""
    if (video_dir / "source.mp4").exists():
        print(f"[fetch] {label} already downloaded")
        return video_dir
    sec_opts = {
        **opts,
        "outtmpl": str(video_dir / "source.%(ext)s"),
        "writeinfojson": False,
        "download_ranges": yt_dlp.utils.download_range_func(None, [(start, end)]),
        "force_keyframes_at_cuts": True,  # exact cut points
    }
    with yt_dlp.YoutubeDL(sec_opts) as ydl:
        vinfo = ydl.extract_info(url, download=True)
    reqs = vinfo.get("requested_downloads") or []
    if not reqs or not reqs[0].get("filepath"):
        print(f"[fetch] {label} failed to download")
        return None
    write_manifest(video_dir, {
        "id": video_dir.name,
        "video_id": info["id"],
        "title": info.get("title"),
        "uploader": info.get("uploader"),
        "channel": info.get("channel") or info.get("uploader"),
        "upload_date": info.get("upload_date"),
        "duration": end - start,
        "section_start": start,
        "section_end": end,
        **extra,
        "source_file": str(reqs[0]["filepath"]),
        "clips": [],
    })
    return video_dir


def _probe_or_exit(url: str) -> dict:
    try:
        return probe(url)
    except RuntimeError as e:
        raise SystemExit(f"[fetch] {e}") from None


def fetch_peaks(url: str, n: int, pad: float) -> list[Path]:
    """Download only the n most-replayed sections of one video."""
    WORK.mkdir(parents=True, exist_ok=True)
    opts = _section_opts()
    info = _probe_or_exit(url)
    heatmap = info.get("heatmap")
    if not heatmap:
        raise SystemExit("This video has no 'Most replayed' data (new or low-view videos "
                         "often don't). Pick the times yourself (app: Pick times, CLI: --ranges) "
                         "or process the whole video (app: Whole video, CLI: no --peaks).")
    sections = peak_sections(heatmap, n, pad, float(info["duration"]))
    dirs: list[Path] = []
    for k, sec in enumerate(sections, 1):
        print(f"[fetch] peak {k}: {_hms(sec['start'])}–{_hms(sec['end'])} "
              f"(replay score {sec['value']:.2f})")
        d = _download_section(url, info, opts, WORK / f"{info['id']}_peak{k}", f"peak {k}",
                              sec["start"], sec["end"], {
                                  "source_url": f"{info.get('webpage_url')}&t={int(sec['peak'])}s",
                                  "peak_center": sec["peak"] - sec["start"],  # seconds into this section
                                  "replay_score": sec["value"],
                              })
        if d:
            dirs.append(d)
    return dirs


def fetch_ranges(url: str, ranges: list[tuple[float, float, float | None]],
                 keep_gaps: bool = False) -> list[Path | None]:
    """Download hand-picked start-end ranges of one video. Each becomes one clip:
    the range as is, or (with a peak) the best part the AI finds near the peak.
    keep_gaps: one entry per range, None where a download failed (so callers can
    tell which range is which)."""
    WORK.mkdir(parents=True, exist_ok=True)
    opts = _section_opts()
    info = _probe_or_exit(url)
    duration = float(info.get("duration") or 0)
    dirs: list[Path] = []
    for k, (start, end, peak) in enumerate(ranges, 1):
        if duration:
            end = min(end, duration)
        how = f", AI picks the best part near {_hms(peak)}" if peak is not None else ""
        print(f"[fetch] range {k}: {_hms(start)}–{_hms(end)}{how}")
        # named by the times (and mode), so editing one range doesn't reuse another's download
        name = f"{info['id']}_{int(start)}-{int(end)}" + (f"_ai{int(peak)}" if peak is not None else "")
        extra = ({"exact_clip": True} if peak is None else  # clip.py keeps the whole section
                 {"peak_center": peak - start})             # ClipFinder, nearest the peak
        d = _download_section(url, info, opts, WORK / name, f"range {k}", start, end, {
            "source_url": f"{info.get('webpage_url')}&t={int(peak if peak is not None else start)}s",
            **extra,
        })
        if d or keep_gaps:
            dirs.append(d)
    return dirs


def main() -> None:
    load_env()
    ap = argparse.ArgumentParser()
    ap.add_argument("urls", nargs="+")
    ap.add_argument("--max", type=int, help="max items per playlist/channel")
    ap.add_argument("--after", help="only videos uploaded on/after YYYYMMDD")
    ap.add_argument("--peaks", type=int, help="only download the N most-replayed sections")
    ap.add_argument("--pad", type=float, default=float(env("PEAK_PAD_SECONDS", "30")))
    ap.add_argument("--ranges", help="only download these start-end ranges, e.g. 1:47:36-1:48:30,2:03:00-2:04:10")
    a = ap.parse_args()
    if a.ranges:
        dirs = [d for u in a.urls for d in fetch_ranges(u, parse_ranges(a.ranges))]
    elif a.peaks:
        dirs = [d for u in a.urls for d in fetch_peaks(u, a.peaks, a.pad)]
    else:
        dirs = fetch(a.urls, a.max, a.after)
    print(json.dumps([str(d) for d in dirs], indent=2))


if __name__ == "__main__":
    main()
