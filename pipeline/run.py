"""Full pipeline: yt-dlp -> ClipsAI -> Postiz.

Usage:
    python -m pipeline.run URL [URL ...] [--max 3] [--top 5] [--mode draft]
    python -m pipeline.run URL --peaks 3 --skip-publish   # only the 3 most-replayed moments
    python -m pipeline.run URL --ranges 1:47:36-1:48:30 --skip-publish   # exactly these times
    python -m pipeline.run URL --peaks 5 --combine --skip-publish   # + one video of all clips
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone

from .common import env, load_env


def main() -> None:
    load_env()
    ap = argparse.ArgumentParser()
    ap.add_argument("urls", nargs="+")
    ap.add_argument("--max", type=int, default=3, help="max videos per playlist/channel")
    ap.add_argument("--after", help="only videos uploaded on/after YYYYMMDD")
    ap.add_argument("--top", type=int, help="clips per video (default CLIPS_PER_VIDEO; 1 per peak)")
    ap.add_argument("--mode", choices=["draft", "schedule", "now"], default=env("POST_MODE", "draft"))
    ap.add_argument("--every-hours", type=float, default=float(env("POST_EVERY_HOURS", "6")))
    ap.add_argument("--skip-publish", action="store_true", help="stop after making clips")
    ap.add_argument("--peaks", type=int,
                    help="only download the N most-replayed sections (one clip each by default)")
    ap.add_argument("--pad", type=float, default=float(env("PEAK_PAD_SECONDS", "30")))
    ap.add_argument("--ranges",
                    help="clip exactly these start-end ranges, e.g. 1:47:36-1:48:30,2:03:00-2:04:10")
    ap.add_argument("--combine", action="store_true",
                    help="also join each video's clips into one video (in time order)")
    ap.add_argument("--transition", choices=["fade", "cut"],
                    help="with --combine: between clips (default COMBINE_TRANSITION, else fade)")
    ap.add_argument("--title", help="with --combine: text over the start (default: the YouTube title)")
    ap.add_argument("--no-title", action="store_true", help="with --combine: no title over the start")
    a = ap.parse_args()

    # Import lazily so each stage's heavy deps load only when needed.
    from .fetch import fetch, fetch_peaks, fetch_ranges, parse_ranges
    from .clip import process

    if a.ranges:
        ranges = parse_ranges(a.ranges)  # bad input fails here, before any download
        video_dirs = [d for u in a.urls for d in fetch_ranges(u, ranges)]
        top = 1
    elif a.peaks:
        video_dirs = [d for u in a.urls for d in fetch_peaks(u, a.peaks, a.pad)]
        top = a.top or 1
    else:
        video_dirs = fetch(a.urls, a.max, a.after)
        top = a.top or int(env("CLIPS_PER_VIDEO", "5"))
    from .export import export
    if env("CAPTION_SPEAKERS", "all") != "all" and env("CAPTIONS", "1") == "1":
        from .speakers import prepare
        prepare(video_dirs)  # learn the streamer's voice from all sections together
    for d in video_dirs:
        process(d, top)
        export(d)  # copy finished clips to ~/Desktop/Clipping and update clips.csv
    if a.combine:
        from .combine import combine
        # --ranges: join in the order the ranges were given (arranged in the app)
        combine(video_dirs, a.transition, "" if a.no_title else a.title, keep_order=bool(a.ranges))

    if a.skip_publish:
        return
    from .publish import publish
    start = datetime.now(timezone.utc) + timedelta(hours=1)
    gap = timedelta(hours=a.every_hours)
    for d in video_dirs:
        publish(d, a.mode, start, gap)
        start += gap * top  # next video's clips continue after this one's


if __name__ == "__main__":
    main()
