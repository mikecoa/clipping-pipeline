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
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from .captions import H, W, encoder_args, find_ffmpeg, title_dialogue, title_style
from .common import env, load_env, read_manifest
from .export import _video_id, _video_meta, library_root, moment_start, safe_name


# transitions between joined clips: our name -> (label, ffmpeg xfade transition).
# "cut" has no xfade: the clips are butted straight together.
TRANSITIONS = {
    "fade": ("Crossfade", "fade"),
    "fadeblack": ("Dip to black", "fadeblack"),
    "fadewhite": ("Flash to white", "fadewhite"),
    "dissolve": ("Dissolve", "dissolve"),
    "slideleft": ("Slide left", "slideleft"),
    "slideup": ("Slide up", "slideup"),
    "smoothleft": ("Smooth swipe", "smoothleft"),
    "wipeleft": ("Wipe", "wipeleft"),
    "circleopen": ("Circle open", "circleopen"),
    "radial": ("Clock wipe", "radial"),
    "zoomin": ("Zoom in", "zoomin"),
    "pixelize": ("Pixelate", "pixelize"),
    "hblur": ("Blur", "hblur"),
    "cut": ("Straight cut", None),
}


def _pieces(clips: list[dict], keep_order: bool = False) -> list[tuple[str, float, float]]:
    """(file, trim from start, length) for each clip, without overlaps.

    Clips play in video order, or in the given order with keep_order (Pick times
    in the app, arranged by hand). A clip that starts inside the one before it
    has that shared part trimmed, so nothing plays twice back to back."""
    start_of = lambda c: float(c.get("start_in_original", c["start"]))
    if not keep_order:
        clips = sorted(clips, key=start_of)
    pieces, prev = [], None  # prev = (start, end) of the last clip used
    for c in clips:
        length = float(c["end"]) - float(c["start"])
        start = start_of(c)
        skip = 0.0
        # carries on from the clip before it; a clip with its own title (Pick times)
        # plays whole, since trimming its start would cut the title off
        if prev and prev[0] <= start < prev[1] and not c.get("title_overlay"):
            skip = prev[1] - start
            if skip >= length - 0.5:  # entirely inside the previous clip
                continue
            prev = (prev[0], start + length)
        else:
            prev = (start, start + length)
        pieces.append((c["file"], skip, length - skip))
    return pieces


def _probe(file: str) -> tuple[float, str]:
    """(duration in seconds, frame rate like '60/1') of a rendered clip."""
    ff = Path(find_ffmpeg())
    probe = ff.with_name(ff.name.replace("ffmpeg", "ffprobe"))
    probe = str(probe) if probe.exists() else (shutil.which("ffprobe") or "ffprobe")
    out = subprocess.run([probe, "-v", "error", "-select_streams", "v:0",
                          "-show_entries", "stream=r_frame_rate:format=duration",
                          "-of", "default=nw=1", file], capture_output=True, text=True).stdout
    info = dict(ln.split("=", 1) for ln in out.split() if "=" in ln)
    return float(info.get("duration", 0)), info.get("r_frame_rate", "30/1")


def _title_ass(title: str, path: Path, seconds: float, start: float = 0.0) -> Path:
    """The joined video's title over the gameplay for `seconds` from `start`,
    in a dark box, fading in and out (same look as a clip's own title)."""
    path.write_text(f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
{title_style()}

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
{title_dialogue(title, start, seconds)}
""", encoding="utf-8")
    return path


# a horizontal compilation: each vertical clip centred over a blurred, darkened
# copy of itself filling the 16:9 frame
WIDE_W, WIDE_H = 1920, 1080


def _wide(i: int, src: str) -> str:
    return (f"{src}split[bg{i}][fg{i}];"
            f"[bg{i}]scale={WIDE_W}:{WIDE_H}:force_original_aspect_ratio=increase,crop={WIDE_W}:{WIDE_H},"
            f"boxblur=28:2,eq=brightness=-0.07:saturation=1.2[bb{i}];"
            f"[fg{i}]scale=-2:{WIDE_H}[ff{i}];[bb{i}][ff{i}]overlay=(W-w)/2:0,")


def starts(lengths: list[float], fade: float) -> list[float]:
    """When each piece begins in the joined video (transitions overlap by `fade`)."""
    out, t = [], 0.0
    for length in lengths:
        out.append(t)
        t += length - fade
    return out


def chapter_lines(names: list[str], lengths: list[float], fade: float) -> list[str]:
    """YouTube chapters ("0:00 Name"): the first at 0:00, each at least 10 s long
    (a shorter piece joins the chapter before it). Empty when YouTube would ignore them
    (fewer than 3)."""
    at = starts(lengths, fade)
    end = at[-1] + lengths[-1] if at else 0.0
    lines, last = [], 0.0
    for i, (name, start) in enumerate(zip(names, at)):
        until = at[i + 1] if i + 1 < len(at) else end
        # too short to be a chapter: it plays as the end of the one before
        if lines and (until - start < 10 or start - last < 10):
            continue
        start = 0.0 if not lines else start
        t = int(start)
        stamp = f"{t // 3600}:{t % 3600 // 60:02d}:{t % 60:02d}" if t >= 3600 else f"{t // 60}:{t % 60:02d}"
        lines.append(f"{stamp} {' '.join(name.split())[:90]}")
        last = start
    return lines if len(lines) >= 3 else []


def _chapters_file(clip_id: str) -> Path:
    from .common import WORK
    import hashlib
    return WORK / "_chapters" / (hashlib.sha1(clip_id.encode()).hexdigest()[:16] + ".txt")


def with_chapters(clip_id: str, description: str) -> str:
    """The YouTube description plus the compilation's chapters, if it has any."""
    try:
        chapters = _chapters_file(clip_id).read_text(encoding="utf-8").strip()
    except OSError:
        return description
    return (description.rstrip() + "\n\nChapters\n" + chapters)[:4900] if chapters else description


def join(pieces: list[tuple[str, float, float]], out: Path,
         transition: str = "fade", fade: float = 0.5, title: str = "",
         title_seconds: float = 3.0, title_start: float = 0.0, layout: str = "vertical") -> list[float]:
    """Concatenate the pieces. `transition` is one of TRANSITIONS: the picture
    changes with that effect over `fade` seconds while the sound cross-fades;
    "cut" butts the clips straight together.
    A non-empty `title` is shown from `title_start` for `title_seconds`.
    layout "horizontal": a 16:9 video, each clip over a blurred copy of itself
    (no joined title: the clips' own titles open each part).
    Returns how long each piece plays, and the fade used, for chapters."""
    effect = TRANSITIONS.get(transition, TRANSITIONS["fade"])[1]
    wide = layout == "horizontal"
    if wide:
        title = ""
    inputs, graph = [], []
    fps = _probe(pieces[0][0])[1]
    lengths = []
    for i, (file, skip, _) in enumerate(pieces):
        inputs += ["-i", str(Path(file).resolve())]
        lengths.append(_probe(file)[0] - skip)
        head = f"[{i}:v]trim=start={skip:.3f},setpts=PTS-STARTPTS,fps={fps},"
        graph.append((_wide(i, head) if wide else head) + f"settb=AVTB,setsar=1,format=yuv420p[v{i}]")
        graph.append(f"[{i}:a]atrim=start={skip:.3f},asetpts=PTS-STARTPTS,"
                     f"aresample=44100,aformat=channel_layouts=stereo[a{i}]")
    # a fade can't be longer than half the shortest clip
    fade = min(fade, min(lengths) / 2) if effect else 0
    if fade < 0.05:
        labels = "".join(f"[v{i}][a{i}]" for i in range(len(pieces)))
        graph.append(f"{labels}concat=n={len(pieces)}:v=1:a=1[vj][a]")
    else:
        v, a, t = "[v0]", "[a0]", lengths[0]
        for i in range(1, len(pieces)):
            last = i == len(pieces) - 1
            nv, na = ("[vj]", "[a]") if last else (f"[vx{i}]", f"[ax{i}]")
            graph.append(f"{v}[v{i}]xfade=transition={effect}:duration={fade:.3f}:"
                         f"offset={t - fade:.3f}{nv}")
            graph.append(f"{a}[a{i}]acrossfade=d={fade:.3f}{na}")
            v, a, t = nv, na, t - fade + lengths[i]
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.stem + ".part.mp4").resolve()
    with tempfile.TemporaryDirectory() as work:
        if title.strip():
            # bare filename + cwd: the subtitles filter chokes on spaces/colons in paths
            _title_ass(title, Path(work) / "title.ass", title_seconds, title_start)
            graph.append("[vj]subtitles=title.ass[v]")
        else:
            graph.append("[vj]null[v]")
        cmd = [find_ffmpeg(), "-y", "-loglevel", "error", *inputs,
               "-filter_complex", ";".join(graph), "-map", "[v]", "-map", "[a]",
               *encoder_args(), "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart",
               str(tmp)]
        subprocess.run(cmd, check=True, cwd=work)
    tmp.replace(out)
    return [*lengths, fade]


def combine(video_dirs: list[Path], transition: str | None = None,
            title: str | None = None, keep_order: bool = False,
            label: str = "all clips", title_start_override: float | None = None) -> list[Path]:
    """One combined video per source video (peak sections of the same video join up).
    keep_order: play clips in the order of video_dirs (hand-arranged ranges)
    instead of the order they happen in the video.
    transition: a TRANSITIONS name (default COMBINE_TRANSITION, else fade);
    its length is COMBINE_FADE_SECONDS (default 0.5).
    title: shown over the first few seconds. None = the YouTube title (unless
    COMBINE_TITLE=0), "" = no title."""
    transition = transition or env("COMBINE_TRANSITION", "fade")
    if transition not in TRANSITIONS:
        print(f"[combine] unknown transition {transition!r}, using a crossfade")
        transition = "fade"
    fade = float(env("COMBINE_FADE_SECONDS", "0.5"))
    # only this run's layout: the same moment can also exist in another format
    layout = env("LAYOUT", "split")
    wide = layout == "landscape"  # landscape clips make a 16:9 video, not a padded vertical one
    groups: dict[str, list[tuple[Path, dict, dict]]] = {}
    for d in video_dirs:
        d = Path(d).resolve()
        m = read_manifest(d)
        for c in m.get("clips", []):
            if Path(c.get("file", "")).exists() and c.get("layout", "split") == layout:
                groups.setdefault(_video_id(m, d), []).append((d, m, c))
    made = []
    for vid, items in groups.items():
        d, m, _ = items[0]
        clips = [c for _, _, c in items]
        if len(clips) < 2:
            print(f"[combine] {vid}: only {len(clips)} clip, nothing to join")
            continue
        channel, date, video_title = _video_meta(m, d)
        title_default = video_title
        exported = next((c["exported_file"] for c in clips if c.get("exported_file")), None)
        folder = (Path(exported).parent if exported else
                  library_root() / safe_name(channel, 60) / safe_name(f"{date} {video_title}", 100))
        # "... - all clips.mp4", or "... - joined A.mp4" for one of several joined videos
        out = folder / (safe_name(f"{date} {video_title}", 80) + f" - {label}"
                        + ("" if layout == "split" else f" ({layout})") + ".mp4")
        pieces = _pieces(clips, keep_order)
        total = sum(p[2] for p in pieces)
        how = ("straight cuts" if transition == "cut"
               else f"{TRANSITIONS[transition][0].lower()}, {fade:g}s")
        how += ", your order" if keep_order else ", video order"
        text = title if title is not None else (title_default if env("COMBINE_TITLE", "1") == "1" else "")
        text = text.replace("{title}", video_title)
        if text:
            how += f', title "{text}"'
        # Preserve legacy behavior for general combines. Pick-times joined
        # groups pass an override because their source clips have no titles.
        first = next((c for c in clips if c["file"] == pieces[0][0]), {})
        title_start = (title_start_override if title_start_override is not None else
                       float(env("TITLE_SECONDS", "3")) if first.get("title_overlay") else 0.0)
        print(f"[combine] joining {len(pieces)} clips ({total:.0f}s, {how})", flush=True)
        join(pieces, out, transition, fade, text, float(env("COMBINE_TITLE_SECONDS", "3")),
             title_start, layout="horizontal" if wide else "vertical")
        # its own row in clips.csv, so it can be sent from Publish like any clip;
        # the caption is its title, else the first clip's
        try:
            from .export import read_sheet
            row = next((r for r in read_sheet(library_root() / "clips.csv")
                        if first.get("clip_id") and r.get("clip_id") == first["clip_id"]), None)
            base = row or {"video_id": vid, "channel": channel, "video_title": video_title,
                           "video_date": date, "source_url": m.get("source_url", "")}
            add_to_sheet(out, base, text or first.get("title_overlay") or first.get("caption") or video_title,
                         _probe(str(out))[0], int(float(first.get("start_in_original", first.get("start", 0)))))
        except (ValueError, OSError) as e:  # outside the library, csv open in Excel
            print(f"[combine] not added to clips.csv: {e}", flush=True)
        try:
            print(f"[combine] {out.relative_to(library_root())}", flush=True)
        except ValueError:
            print(f"[combine] {out}", flush=True)
        made.append(out)
    return made


JOINED = re.compile(r" - (all clips|joined( \w+)?( \d+)?)( \([a-z-]+\))?$")


def add_to_sheet(out: Path, base: dict, caption: str, duration: float, start: int) -> str:
    """Give a joined video its own clips.csv row ("<video>@<start>j<hash>"), so it
    shows under Publish and can be sent like any clip. `base` is a row (or the
    fields) of the video it came from. Returns the clip id."""
    import hashlib

    from .export import SHEET_COLUMNS, read_sheet, write_sheet
    root = library_root()
    sheet = root / "clips.csv"
    rel = str(out.resolve().relative_to(root.resolve()))
    rows = {r["clip_id"]: r for r in read_sheet(sheet)}
    old = next((r for r in rows.values() if r.get("file") == rel), None)
    if old:  # made again (same name): keep its row, statuses and edits
        old["duration_s"] = f"{duration:.0f}"
        write_sheet(sheet, list(rows.values()))
        return old["clip_id"]
    vid = (base.get("clip_id") or "").partition("@")[0] or base.get("video_id") or "video"
    tag = hashlib.sha1(rel.encode("utf-8")).hexdigest()[:6]
    caption = " ".join(caption.split())[:150]
    row = {**{k: "" for k in SHEET_COLUMNS}, "clip_id": f"{vid}@{int(start)}j{tag}", "status": "ready",
           "caption": caption, "auto_caption": caption, "channel": base.get("channel", ""),
           "video_title": base.get("video_title", ""), "video_date": base.get("video_date", ""),
           "start_in_video": base.get("start_in_video", ""), "duration_s": f"{duration:.0f}", "file": rel,
           "source_url": base.get("source_url", "")}
    rows[row["clip_id"]] = row
    write_sheet(sheet, list(rows.values()))
    return row["clip_id"]


def register_joined_files() -> int:
    """Joined videos in the library without a clips.csv row (made before joined
    videos got one) are added, so they can be published. Returns how many."""
    from .export import read_sheet
    root = library_root()
    rows = read_sheet(root / "clips.csv")
    known = {r.get("file") for r in rows}
    by_folder: dict[str, list[dict]] = {}
    for r in rows:
        if r.get("file") and moment_start(r.get("clip_id") or "") is not None:
            by_folder.setdefault(str(Path(r["file"]).parent), []).append(r)
    added = 0
    for folder, clips in by_folder.items():
        d = root / folder
        if not d.is_dir():
            continue
        for f in sorted(d.glob("*.mp4")):
            rel = str(f.relative_to(root))
            m = JOINED.search(f.stem)
            if not m or rel in known:
                continue
            base = min(clips, key=lambda r: moment_start(r["clip_id"]))
            caption = f"{base.get('video_title') or f.stem} ({m.group(1)})"
            add_to_sheet(f, base, caption, _probe(str(f))[0], moment_start(base["clip_id"]))
            added += 1
    return added


def join_library(clip_ids: list[str], transition: str | None = None, title: str = "",
                 caption: str = "", layout: str = "vertical") -> Path:
    """Join clips already in your Clipping library (clips.csv ids, in this order)
    into one video next to the first clip, and add it to clips.csv so it can be
    published like any clip. `title` (optional) is shown over its start.
    layout "horizontal": a 16:9 YouTube compilation with chapters for its description."""
    import hashlib

    from .export import read_sheet, write_sheet
    transition = transition or env("COMBINE_TRANSITION", "fade")
    if transition not in TRANSITIONS:
        transition = "fade"
    fade = float(env("COMBINE_FADE_SECONDS", "0.5"))
    root = library_root()
    sheet = root / "clips.csv"
    rows = {r["clip_id"]: r for r in read_sheet(sheet)}
    picked = [rows[i] for i in clip_ids if i in rows and (root / rows[i].get("file", "")).is_file()]
    if len(picked) < 2:
        raise SystemExit("[combine] tick at least 2 clips whose files still exist")
    first = picked[0]
    caption = " ".join((caption or title or first.get("caption") or "").split())[:150]
    folder = (root / first["file"]).parent
    kind = "compilation" if layout == "horizontal" else "joined"
    out = folder / (safe_name(f"{first.get('video_date', '')} {caption}", 80) + f" - {kind}.mp4")
    k = 2
    while out.exists():
        out = folder / (safe_name(f"{first.get('video_date', '')} {caption}", 80) + f" - {kind} {k}.mp4")
        k += 1
    pieces = [(str(root / r["file"]), 0.0, _probe(str(root / r["file"]))[0]) for r in picked]
    total = sum(p[2] for p in pieces)
    how = "straight cuts" if transition == "cut" else f"{TRANSITIONS[transition][0].lower()}, {fade:g}s"
    how += ", 16:9 with chapters" if layout == "horizontal" else ""
    print(f"[combine] joining {len(pieces)} clips ({total:.0f}s, {how})", flush=True)
    played = join(pieces, out, transition, fade, title.strip(), float(env("COMBINE_TITLE_SECONDS", "3")),
                  layout=layout)
    # a row of its own: "<video>@<first start>j<hash>" keeps the source video for post texts
    vid, _, at = first["clip_id"].partition("@")
    start = re.match(r"\d*", at).group() or "0"  # digits before any "j..." of an earlier join
    tag = hashlib.sha1("|".join(r["clip_id"] for r in picked).encode()).hexdigest()[:6]
    row = {**{k: "" for k in first}, "clip_id": f"{vid}@{start}j{tag}",
           "status": "ready", "caption": caption, "auto_caption": caption,
           "channel": first.get("channel", ""), "video_title": first.get("video_title", ""),
           "video_date": first.get("video_date", ""), "start_in_video": first.get("start_in_video", ""),
           "duration_s": f"{total:.0f}", "file": str(out.relative_to(root)),
           "source_url": first.get("source_url", "")}
    rows[row["clip_id"]] = row
    write_sheet(sheet, list(rows.values()))
    if layout == "horizontal":
        chapters = chapter_lines([r.get("caption") or "Clip" for r in picked], played[:-1], played[-1])
        if chapters:
            path = _chapters_file(row["clip_id"])
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("\n".join(chapters) + "\n", encoding="utf-8")
            print("[combine] chapters for the YouTube description:", flush=True)
            for line in chapters:
                print(f"[combine]   {line}", flush=True)
    print(f"[combine] {out.relative_to(root)}", flush=True)
    return out


def main() -> None:
    load_env()
    ap = argparse.ArgumentParser()
    ap.add_argument("video_dirs", type=Path, nargs="*")
    ap.add_argument("--transition", choices=list(TRANSITIONS),
                    help="between clips (default COMBINE_TRANSITION, else fade)")
    ap.add_argument("--title", help='text over the start (default: the YouTube title)')
    ap.add_argument("--no-title", action="store_true", help="no title over the start")
    ap.add_argument("--keep-order", action="store_true",
                    help="join in the order the folders are given, not video order")
    ap.add_argument("--clip-ids", help="join these clips.csv clips (comma-separated, in order) "
                                       "instead of work folders")
    ap.add_argument("--caption", default="", help="with --clip-ids: the joined video's post caption")
    ap.add_argument("--layout", choices=["vertical", "horizontal"], default="vertical",
                    help="with --clip-ids: horizontal = a 16:9 compilation with YouTube chapters")
    a = ap.parse_args()
    if a.clip_ids:
        out = join_library([i for i in a.clip_ids.split(",") if i], a.transition,
                           "" if a.no_title else (a.title or ""), a.caption, a.layout)
        if env("TG_JOB_DELIVERY") == "1":
            from .telegram_delivery import deliver_exports
            deliver_exports([out])
    elif a.video_dirs:
        combine(a.video_dirs, a.transition, "" if a.no_title else a.title, a.keep_order)
    else:
        ap.error("give work/<id> folders or --clip-ids")


if __name__ == "__main__":
    main()
