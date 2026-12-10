"""Stage 2b — export finished clips to an organised library on the Desktop.

    ~/Desktop/Clipping/
        clips.csv                       <- one row per clip: assign accounts here
        accounts.json                   <- your clipping accounts -> Postiz channels
        <Channel>/
            <YYYY-MM-DD> <Video title>/
                1h48m23s - <caption>.mp4
                1h48m23s - <caption>.txt   (caption, hashtags, source credit)

Usage:
    python -m pipeline.export work/<video_id> [work/<other_id> ...]
    python -m pipeline.export --all            # every processed video in work/

clips.csv columns you edit: account (name from accounts.json; several
separated by ";"), caption (used as the post text/title), status (set to
"skip" to never post). Re-exporting never overwrites those columns.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import shutil
import sys
from pathlib import Path

from .common import WORK, env, load_env, read_manifest, write_manifest

SHEET_COLUMNS = [
    "clip_id", "account", "status", "caption", "channel", "video_title", "video_date",
    "start_in_video", "duration_s", "file", "source_url", "posted_at", "postiz_post_ids",
    "auto_caption",  # what export last wrote as the caption (to tell your edits apart)
]
EDITABLE = {"account", "status", "caption", "posted_at", "postiz_post_ids"}

ACCOUNTS_TEMPLATE = {
    "_how_to": ("One entry per clipping account. List the Postiz integration ids of that "
                "account's YouTube/TikTok/Instagram channels "
                "(see: python -m pipeline.publish --list-integrations). "
                "Then type the account name in the 'account' column of clips.csv."),
    "ExampleAccount": {"postiz_integration_ids": []},
}


def desktop_dir() -> Path:
    """The user's real Desktop. On Windows it is often redirected into OneDrive
    (C:\\Users\\<you>\\OneDrive\\Desktop), so ask Windows instead of guessing."""
    if sys.platform == "win32":
        try:
            import winreg
            key = r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders"
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as k:
                value, _ = winreg.QueryValueEx(k, "Desktop")
            path = Path(os.path.expandvars(value))
            if path.is_dir():
                return path
        except OSError:
            pass
    return Path.home() / "Desktop"


def library_root() -> Path:
    custom = env("CLIPPING_DIR")
    return Path(custom).expanduser() if custom else desktop_dir() / "Clipping"


def safe_name(text: str, limit: int = 80) -> str:
    """Make text safe for a macOS/Windows folder or file name."""
    text = re.sub(r'[\\/:*?"<>|\x00-\x1f]', " ", text or "")
    text = re.sub(r"\s+", " ", text).strip().rstrip(". ")
    if len(text) > limit:
        cut = text[:limit]
        # back to a whole word when one ends near the limit (Japanese/Chinese have no spaces)
        cut = cut.rsplit(" ", 1)[0] if " " in cut[-20:] else cut
        text = cut.rstrip(". ")
    return text or "untitled"


# a clip in another layout than the default split one is a separate clip: "<video>@<start>-<layout>"
MOMENT_ID = re.compile(r"^(\d+)(?:-([a-z-]+))?$")


def clip_id_for(video_id: str, start: float, layout: str = "split") -> str:
    return f"{video_id}@{int(start)}" + ("" if layout in ("", "split") else f"-{layout}")


def moment_start(clip_id: str) -> int | None:
    """Where a single clip starts in its video, or None for a joined video ("@358j1a2b3c")."""
    m = MOMENT_ID.match((clip_id or "").partition("@")[2])
    return int(m.group(1)) if m else None


def _stamp(seconds: float) -> str:
    s = int(seconds)
    h, m, s = s // 3600, s % 3600 // 60, s % 60
    return f"{h}h{m:02d}m{s:02d}s" if h else f"{m:02d}m{s:02d}s"


def _video_id(manifest: dict, video_dir: Path) -> str:
    """YouTube id of the full video (section folders are <id>_peakN / <id>_start-end)."""
    return manifest.get("video_id") or (manifest.get("id") or video_dir.name).split("_peak")[0]


def _video_meta(manifest: dict, video_dir: Path) -> tuple[str, str, str]:
    """(channel, upload date YYYY-MM-DD, title). Falls back to the full video's
    info.json for runs fetched before channel/date were stored in the manifest."""
    channel, date, title = manifest.get("channel"), manifest.get("upload_date"), manifest.get("title")
    if not (channel and date):
        base = _video_id(manifest, video_dir)
        info_file = WORK / base / "source.info.json"
        if info_file.exists():
            info = json.loads(info_file.read_text(encoding="utf-8"))
            channel = channel or info.get("channel") or info.get("uploader")
            date = date or info.get("upload_date")
            title = title or info.get("title")
    channel = channel or manifest.get("uploader") or "Unknown channel"
    if date and len(date) == 8 and date.isdigit():
        date = f"{date[:4]}-{date[4:6]}-{date[6:]}"
    return channel, date or "unknown-date", title or "Untitled"


def read_sheet(path: Path) -> list[dict]:
    from .cloud_store import configured, read_collection
    if path.resolve() == (library_root() / "clips.csv").resolve() and configured():
        return list(read_collection("clips").values())
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def mark_on_pc(rows: list[dict]) -> bool:
    """Flag each cloud clip row with whether its video file is still in the library,
    so the companion site can hide deleted clips. Returns True if any flag changed."""
    root = library_root()
    changed = False
    for r in rows:
        flag = "1" if r.get("file") and (root / r["file"]).is_file() else "0"
        if r.get("on_pc") != flag:
            r["on_pc"], changed = flag, True
    return changed


def write_sheet(path: Path, rows: list[dict]) -> None:
    rows.sort(key=lambda r: (r.get("channel", ""), r.get("video_date", ""), r.get("start_in_video", "")))
    from .cloud_store import configured, replace_collection
    if path.resolve() == (library_root() / "clips.csv").resolve() and configured():
        mark_on_pc(rows)
        replace_collection("clips", {r["clip_id"]: r for r in rows})
        return
    tmp = path.with_suffix(".tmp")
    # utf-8-sig so Excel shows non-English titles correctly
    with tmp.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=SHEET_COLUMNS, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    try:
        tmp.replace(path)
    except PermissionError:
        # Windows: Excel locks a CSV while it's open.
        raise SystemExit(f"Can't update {path.name} — close it in Excel/Numbers and run again. "
                         f"(The new version is saved as {tmp.name}.)")


def ensure_library() -> Path:
    root = library_root()
    root.mkdir(parents=True, exist_ok=True)
    acc = root / "accounts.json"
    if not acc.exists():
        acc.write_text(json.dumps(ACCOUNTS_TEMPLATE, indent=2), encoding="utf-8")
    return root


def export(video_dir: Path) -> list[dict]:
    video_dir = video_dir.resolve()
    manifest = read_manifest(video_dir)
    clips = [c for c in manifest.get("clips", []) if Path(c.get("file", "")).exists()]
    if not clips:
        print(f"[export] {video_dir.name}: no finished clips")
        return []

    root = ensure_library()
    channel, date, title = _video_meta(manifest, video_dir)
    folder = root / safe_name(channel, 60) / safe_name(f"{date} {title}", 100)
    folder.mkdir(parents=True, exist_ok=True)

    sheet_path = root / "clips.csv"
    rows = {r["clip_id"]: r for r in read_sheet(sheet_path)}
    hashtags = env("HASHTAGS", "")
    exported = []

    for c in clips:
        start_orig = float(c.get("start_in_original", c["start"]))
        layout = c.get("layout") or "split"
        clip_id = clip_id_for(_video_id(manifest, video_dir), start_orig, layout)
        stem = safe_name(f"{_stamp(start_orig)} - {c['caption']}", 90)
        if layout != "split":  # next to the vertical version, not over it
            stem = f"{stem} ({layout})"
        dest = folder / f"{stem}.mp4"
        shutil.copy2(c["file"], dest)

        url = manifest.get("source_url") or ""
        url = re.sub(r"([?&])t=\d+s?", r"\1", url).rstrip("?&")
        url = f"{url}{'&' if '?' in url else '?'}t={int(start_orig)}s" if url else ""
        (folder / f"{stem}.txt").write_text(
            f"{c['caption']}\n\n{hashtags}\n\nSource: {channel} — {url}\n\n"
            f"Transcript:\n{c.get('text', '')}\n", encoding="utf-8")

        row = rows.get(clip_id, {})
        old = row.get("file")
        if old and old != str(dest.relative_to(root)):  # re-rendered under a new name
            for f in (root / old, (root / old).with_suffix(".txt")):
                f.unlink(missing_ok=True)
        row.update({
            "clip_id": clip_id,
            "channel": channel,
            "video_title": title,
            "video_date": date,
            "start_in_video": _stamp(start_orig),
            "duration_s": f"{float(c['end']) - float(c['start']):.0f}",
            "file": str(dest.relative_to(root)),
            "source_url": url,
        })
        for k in EDITABLE:  # keep what you've typed in the sheet
            row.setdefault(k, "")
        # The caption follows the clip (its title, or the streamer's words) unless you
        # edited it: auto_caption remembers what export last wrote, so an edit shows
        # up as a difference. Older rows without it take the clip's explicit title.
        auto = row.get("auto_caption")
        edited = row["caption"] and (row["caption"] != auto if auto else not c.get("title_overlay"))
        if not edited:
            row["caption"] = c["caption"]
        row["auto_caption"] = c["caption"]
        row["status"] = row["status"] or "ready"
        rows[clip_id] = row
        c["exported_file"] = str(dest)
        c["clip_id"] = clip_id
        exported.append(row)
        print(f"[export] {dest.relative_to(root)}")

    write_sheet(sheet_path, list(rows.values()))
    write_manifest(video_dir, manifest)
    return exported


def main() -> None:
    load_env()
    ap = argparse.ArgumentParser()
    ap.add_argument("video_dirs", type=Path, nargs="*")
    ap.add_argument("--all", action="store_true", help="export every processed video in work/")
    a = ap.parse_args()
    dirs = sorted(p.parent for p in WORK.glob("*/manifest.json")) if a.all else a.video_dirs
    if not dirs:
        ap.error("give work/<id> folders or --all")
    for d in dirs:
        export(d)
    print(f"[export] library: {library_root()}")


if __name__ == "__main__":
    main()
