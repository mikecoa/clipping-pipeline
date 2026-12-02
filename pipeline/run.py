"""Full pipeline: yt-dlp -> ClipsAI -> Postiz.

Usage:
    python -m pipeline.run URL [URL ...] [--max 3] [--top 5] [--mode draft]
    python -m pipeline.run URL --peaks 3 --skip-publish   # only the 3 most-replayed moments
    python -m pipeline.run URL --ranges 1:47:36-1:48:30 --skip-publish   # exactly these times
    python -m pipeline.run URL --peaks 5 --combine --skip-publish   # + one video of all clips
"""
from __future__ import annotations

import argparse
import json
from datetime import datetime, timedelta, timezone

from .combine import TRANSITIONS
from .common import env, load_env, read_manifest, write_manifest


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
    ap.add_argument("--transition", choices=list(TRANSITIONS),
                    help="with --combine: between clips (default COMBINE_TRANSITION, else fade)")
    ap.add_argument("--title", help="with --combine: text over the start (default: the YouTube title)")
    ap.add_argument("--no-title", action="store_true", help="with --combine: no title over the start")
    ap.add_argument("--join", help="with --ranges --combine: join these ranges by number "
                                   "(e.g. 1,3,4); joined ranges are not also exported separately")
    ap.add_argument("--join-groups",
                    help='with --ranges --combine: several joined videos, as JSON, e.g. '
                         '\'[{"ranges": [1, 3], "title": "Best fails"}, {"ranges": [2, 4, 5]}]\' '
                         '(one video per group, in the order its ranges were given)')
    ap.add_argument("--clip-titles",
                    help='with --ranges: a JSON list with a title for each range, shown over that '
                         'clip\'s first seconds and used as its name, e.g. \'["Hell nah", ""]\' '
                         '("" = no title)')
    a = ap.parse_args()

    # Import lazily so each stage's heavy deps load only when needed.
    from .fetch import fetch, fetch_peaks, fetch_ranges, parse_ranges
    from .clip import process

    groups = None  # several joined videos: [(range numbers, title or None)]
    if a.ranges:
        ranges = parse_ranges(a.ranges)  # bad input fails here, before any download
        if a.join_groups:
            groups = _groups(a.join_groups, len(ranges))
        join = _numbers(a.join, len(ranges)) if a.join else set(range(1, len(ranges) + 1))
        joined_ranges = ({n for nums, _ in groups for n in nums} if groups else
                         (join if a.combine else set()))
        slots = [d for u in a.urls for d in fetch_ranges(u, ranges, keep_gaps=True)]
        video_dirs = [d for d in slots if d]
        join_dirs = [d for i, d in enumerate(slots) if d and i % len(ranges) + 1 in join]
        titles = _titles(a.clip_titles, len(ranges))
        for i, d in enumerate(slots):
            if d:  # stored in the section's manifest; clip.py burns it in
                m = read_manifest(d)
                range_number = i % len(ranges) + 1
                # Joined outputs use one group title from combine.py. Keep
                # member clips title-free so no per-range title is baked in.
                m["clip_title"] = "" if range_number in joined_ranges else titles[range_number - 1]
                write_manifest(d, m)
        top = 1
    elif a.peaks:
        video_dirs = [d for u in a.urls for d in fetch_peaks(u, a.peaks, a.pad)]
        join_dirs = video_dirs
        top = a.top or 1
    else:
        video_dirs = fetch(a.urls, a.max, a.after)
        join_dirs = video_dirs
        top = a.top or int(env("CLIPS_PER_VIDEO", "5"))
    from .export import export, library_root
    outputs = []
    if env("CAPTION_SPEAKERS", "streamer") != "all" and env("CAPTIONS", "1") == "1":
        from .speakers import prepare
        prepare(video_dirs)  # learn the streamer's voice from all sections together
    for d in video_dirs:
        process(d, top)
        if not (a.ranges and a.combine and (i := slots.index(d) % len(ranges) + 1) in joined_ranges):
            outputs.extend(library_root() / row["file"] for row in export(d))
    if a.combine and groups:
        from .combine import combine
        for k, (nums, title) in enumerate(groups):
            dirs = [d for n in nums for i, d in enumerate(slots) if d and i % len(ranges) + 1 == n]
            label = f"joined {chr(65 + k)}" if len(groups) > 1 else "joined"
            outputs.extend(combine(dirs, a.transition, "" if a.no_title else title, keep_order=True,
                                   label=label, title_start_override=0.0))
    elif a.combine:
        from .combine import combine
        # --ranges: join in the order the ranges were given (arranged in the app)
        outputs.extend(combine(join_dirs, a.transition, "" if a.no_title else a.title, keep_order=bool(a.ranges)))

    if env("TG_JOB_DELIVERY") == "1":
        from .telegram_delivery import deliver_exports
        deliver_exports(outputs)
    if a.skip_publish:
        return
    from .publish import publish
    start = datetime.now(timezone.utc) + timedelta(hours=1)
    gap = timedelta(hours=a.every_hours)
    for d in video_dirs:
        publish(d, a.mode, start, gap)
        start += gap * top  # next video's clips continue after this one's


def _titles(spec: str | None, count: int) -> list[str]:
    """--clip-titles JSON -> one title per range ('' where none was given)."""
    if not spec:
        return [""] * count
    try:
        titles = json.loads(spec)
    except json.JSONDecodeError:
        raise SystemExit('--clip-titles takes a JSON list, e.g. \'["First title", ""]\'')
    if not isinstance(titles, list):
        raise SystemExit("--clip-titles takes a JSON list of titles")
    titles = [" ".join(str(t or "").split())[:120] for t in titles]
    return (titles + [""] * count)[:count]


def _groups(spec: str, count: int) -> list[tuple[list[int], str | None]]:
    """--join-groups JSON -> [(range numbers in order, title or None = no title)]."""
    try:
        data = json.loads(spec)
    except json.JSONDecodeError:
        raise SystemExit("--join-groups takes JSON, e.g. '[{\"ranges\": [1, 3]}]'")
    out = []
    for g in data if isinstance(data, list) else []:
        nums = [int(n) for n in (g.get("ranges") or []) if str(n).isdigit() and 1 <= int(n) <= count]
        nums = list(dict.fromkeys(nums))
        if len(nums) >= 2:
            title = " ".join(str(g.get("title") or "").split())[:200]
            out.append((nums, title))
    if not out:
        raise SystemExit("--join-groups: each joined video needs at least 2 ranges")
    return out


def _numbers(spec: str, count: int) -> set[int]:
    """'1,3,4' -> {1, 3, 4}; each must be a range number from 1 to count."""
    try:
        nums = {int(x) for x in spec.replace(" ", "").split(",") if x}
    except ValueError:
        raise SystemExit(f"--join takes range numbers like 1,3,4, not {spec!r}")
    if bad := sorted(n for n in nums if not 1 <= n <= count):
        raise SystemExit(f"--join: there is no range {bad[0]} (there are {count})")
    return nums


if __name__ == "__main__":
    main()
