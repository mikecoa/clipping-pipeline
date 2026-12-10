"""Learn streamers' voices from their own videos, for named-voice captions.

When a clip is made with a color per voice (CAPTION_SPEAKERS=voices), the people
of its video are its streamer and the streamers tagged in its description
(@handles). Anyone the voice library (voices.py) hasn't sampled yet is sampled
once, from their own channel:

1. their latest streams (yt-dlp's channel listing, no download), then a few
   minutes of audio from the middle of up to ENROLL_VIDEOS of them;
2. speaker detection on each, and the voice that recurs across the videos is
   theirs (collab partners and game voices change from stream to stream). With a
   single video, only a voice that clearly talks most counts;
3. their profile picture, saved round, for beside their captions.

A handle with no clear voice (an agency's channel, a social account) is noted
and tried again after ENROLL_RETRY_DAYS. Audio is kept in work/_voices.
"""
from __future__ import annotations

import json
import re
import time
import urllib.request
from pathlib import Path

import numpy as np

from . import voices
from .common import WORK, env

SOCIAL = re.compile(r"twitter|x\.com|tiktok|instagram|threads|bsky|bluesky|twitch|facebook|discord|"
                    r"公式|official|\bX\b|𝕏", re.I)
HANDLE = re.compile(r"(?<![\w./@])@([A-Za-z0-9][A-Za-z0-9._-]{2,29})")
YT_HANDLE = re.compile(r"youtube\.com/@([A-Za-z0-9][A-Za-z0-9._-]{2,29})", re.I)


def tagged_handles(description: str, own: str = "") -> list[str]:
    """@handles of the people tagged in a video's description: bare @handles and
    youtube.com/@ links, but not social-media accounts or the agency's channel
    (lines mentioning X/Twitter, TikTok, "official", …) or the streamer's own."""
    out: list[str] = []
    for line in (description or "").splitlines():
        found = [f"@{h}" for h in YT_HANDLE.findall(line)]
        if not SOCIAL.search(line):
            found += [f"@{h}" for h in HANDLE.findall(line)]
        for h in found:
            h = h.rstrip(".")
            if h.lower() != own.lower() and h.lower() not in (x.lower() for x in out):
                out.append(h)
    return out[:int(env("ENROLL_MAX_TAGGED", "6"))]


def video_people(video_id: str) -> list[dict]:
    """[{handle, channel_id, channel, uploader: bool}] for a YouTube video."""
    from .fetch import probe
    info = probe(f"https://www.youtube.com/watch?v={video_id}")
    own = info.get("uploader_id") or ""
    people = [{"handle": own, "channel_id": info.get("channel_id") or "",
               "channel": info.get("channel") or info.get("uploader") or "", "uploader": True}]
    people += [{"handle": h, "channel_id": "", "channel": "", "uploader": False}
               for h in tagged_handles(info.get("description") or "", own)]
    return people


def _channel(handle: str) -> dict:
    """The channel's name, id, picture and latest videos (no download)."""
    import yt_dlp

    from .fetch import _section_opts
    out = {}
    for tab in ("streams", "videos"):
        opts = {**_section_opts(), "quiet": True, "no_warnings": True, "extract_flat": True,
                "playlistend": 12, "ignoreerrors": True, "logger": _Quiet()}
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(f"https://www.youtube.com/{handle}/{tab}", download=False) or {}
        entries = [e for e in info.get("entries") or [] if e and e.get("id")
                   and e.get("live_status") not in ("is_live", "is_upcoming", "post_live")]
        if not out:
            avatar = next((t.get("url") for t in info.get("thumbnails") or [] if t.get("id") == "avatar_uncropped"),
                          None)
            out = {"channel": info.get("channel") or info.get("uploader") or "",
                   "channel_id": info.get("channel_id") or "", "avatar_url": avatar, "entries": []}
        out["entries"] += [{"id": e["id"], "duration": e.get("duration") or 0} for e in entries]
        if sum(1 for e in out["entries"] if e["duration"] >= 900) >= 3:
            break
    return out


class _Quiet:
    def debug(self, msg): pass
    def warning(self, msg): pass
    def error(self, msg): pass


def _audio(video_id: str, start: float, seconds: float, folder: Path) -> Path | None:
    import yt_dlp

    from .fetch import _section_opts
    have = list(folder.glob(f"{video_id}.*"))
    if have:
        return have[0]
    opts = {**_section_opts(), "format": "bestaudio[ext=m4a]/bestaudio", "quiet": True, "no_warnings": True,
            "outtmpl": str(folder / f"{video_id}.%(ext)s"), "writeinfojson": False, "logger": _Quiet(),
            "download_ranges": yt_dlp.utils.download_range_func(None, [(start, start + seconds)])}
    opts.pop("merge_output_format", None)
    opts.pop("format_sort", None)
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(f"https://www.youtube.com/watch?v={video_id}", download=True)
    except Exception as e:  # noqa: BLE001 - members-only, removed, …: try the next video
        print(f"[voices]   skipped {video_id}: {str(e).splitlines()[0][:120]}", flush=True)
        return None
    reqs = (info or {}).get("requested_downloads") or []
    path = Path(reqs[0]["filepath"]) if reqs and reqs[0].get("filepath") else None
    return path if path and path.exists() else None


def recurring_voice(sections: list[dict], threshold: float) -> tuple[list, str] | None:
    """The voice in most of the sections (each a speaker detection result): its
    embeddings (one per section it's in) and how it was found; None if unclear."""
    cands = []  # (section, label, unit embedding, talk seconds)
    for i, d in enumerate(sections):
        for spk, emb in d["embeddings"].items():
            if d["talk"].get(spk, 0) >= 15 and np.all(np.isfinite(emb)):
                cands.append((i, spk, voices._unit(emb), d["talk"][spk]))
    best, best_key, best_matches = None, (-1, 0.0), []
    for c in cands:
        matches: dict[int, tuple] = {}
        for o in cands:
            if o[0] != c[0] and float(c[2] @ o[2]) >= threshold and (o[0] not in matches or o[3] > matches[o[0]][3]):
                matches[o[0]] = o
        key = (len(matches), c[3])
        if key > best_key:
            best, best_key, best_matches = c, key, list(matches.values())
    if best is None:
        return None
    if len(sections) > 1:
        if best_key[0] < 1:  # in only one video: not clearly theirs
            return None
        how = f"in {best_key[0] + 1} of {len(sections)} of their videos"
    else:
        total = sum(sections[0]["talk"].values()) or 1
        if best[3] / total < .55:
            return None
        how = "talks most in their latest video"
    return [best[2], *[m[2] for m in best_matches]], how


def _save_avatar(url: str, person: dict) -> None:
    from PIL import Image
    folder = voices.voices_dir() / "avatars"
    folder.mkdir(parents=True, exist_ok=True)
    raw = folder / f"{person['id']}.download"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        raw.write_bytes(r.read())
    img = Image.open(raw).convert("RGB")
    side = min(img.size)
    img = img.crop(((img.width - side) // 2, (img.height - side) // 2,
                    (img.width + side) // 2, (img.height + side) // 2)).resize((256, 256), Image.LANCZOS)
    img.save(folder / f"{person['id']}.png")
    raw.unlink(missing_ok=True)
    person["avatar"] = f"{person['id']}.png"


def sample(handle: str, channel: str = "", channel_id: str = "", skip_video: str = "",
           force: bool = False) -> dict | None:
    """Make sure the library knows this streamer's voice and picture; returns the
    person, or None when no clear voice was found."""
    from .speakers import diarize_file
    lib = voices.load_library()
    people = lib["people"]
    person = voices.find_person(people, handle, channel_id, channel)
    if person and person.get("sampled_from") and not force:
        return person
    note = lib["skipped"].get(handle.lower())
    retry = float(env("ENROLL_RETRY_DAYS", "30")) * 86400
    if note and not force and time.time() - time.mktime(time.strptime(note["date"], "%Y-%m-%d")) < retry:
        return person
    print(f"[voices] learning {handle}'s voice from their videos…", flush=True)
    ch = _channel(handle)
    if not ch.get("channel_id"):
        return _skip(lib, handle, person, "no YouTube channel with that handle")
    if not person:
        person = voices.find_person(people, "", ch["channel_id"], ch["channel"])
    picks = [e for e in ch["entries"] if e["duration"] >= 900 and e["id"] != skip_video][:int(env("ENROLL_VIDEOS", "3"))]
    if not picks:
        picks = [e for e in ch["entries"] if e["duration"] >= 240 and e["id"] != skip_video][:1]
    folder = WORK / "_voices" / re.sub(r"[^\w.-]", "_", handle.lstrip("@"))
    folder.mkdir(parents=True, exist_ok=True)
    seconds = float(env("ENROLL_SECONDS", "180"))
    sections, used = [], []
    for e in picks:
        audio = _audio(e["id"], max(0.0, e["duration"] * .4), min(seconds, e["duration"] * .5), folder)
        if not audio:
            continue
        cache = audio.with_suffix(".speakers.json")
        if cache.exists():
            d = json.loads(cache.read_text(encoding="utf-8"))
        else:
            d = diarize_file(audio, audio.with_suffix(".wav"))
            cache.write_text(json.dumps(d), encoding="utf-8")
        sections.append(d)
        used.append(e["id"])
    found = recurring_voice(sections, voices._threshold()) if sections else None
    if not found:
        return _skip(lib, handle, person, "no voice that's clearly theirs in their latest videos")
    prints, how = found
    if not person:  # a person you named from a clip before, with this voice
        loose = [p for p in people if not p.get("handle") and not p.get("sampled_from")]
        mean = voices._unit(np.mean(prints, axis=0))
        person = max(loose, key=lambda p: voices.score(mean, p), default=None)
        if person and voices.score(mean, person) < voices._threshold():
            person = None
    if not person:
        person = voices.new_person(people, ch["channel"] or handle)
    person.update(handle=handle, channel_id=ch["channel_id"], channel=ch["channel"] or person.get("channel", ""),
                  sampled_from=used)
    old = [s for s in person.get("samples", [])]
    person["samples"] = [voices._unit(p).round(5).tolist() for p in prints[:4]]
    person["core_samples"] = len(person["samples"])
    for s in old[-(voices.MAX_SAMPLES - person["core_samples"]):]:
        person["samples"].append(s)
    if ch.get("avatar_url"):
        try:
            _save_avatar(ch["avatar_url"], person)
        except Exception as e:  # noqa: BLE001 - the voice still counts without a picture
            print(f"[voices]   couldn't save {handle}'s picture: {e}", flush=True)
    lib["skipped"].pop(handle.lower(), None)
    voices.save_library(lib)
    print(f"[voices] learned {person['name']} ({handle}): {how}", flush=True)
    return person


def _skip(lib: dict, handle: str, person: dict | None, why: str) -> dict | None:
    lib["skipped"][handle.lower()] = {"date": voices.today(), "why": why}
    voices.save_library(lib)
    print(f"[voices] {handle}: {why}; not captioned by name", flush=True)
    return person


def prepare_video(video_dir: Path, manifest: dict) -> list[str]:
    """Sample this video's streamer and tagged streamers when needed; the ids of
    the people in the library who are in this video. Kept in the manifest."""
    from .common import write_manifest
    if manifest.get("voice_handles") is None:
        try:
            found = video_people(manifest["video_id"])
        except Exception as e:  # noqa: BLE001 - offline or refused: match against everyone
            print(f"[voices] couldn't read the video's details ({e}); matching voices against everyone",
                  flush=True)
            return []
        manifest["voice_handles"] = found
        write_manifest(video_dir, manifest)
    ids = []
    for p in manifest["voice_handles"]:
        if not p.get("handle"):
            continue
        try:
            person = sample(p["handle"], p.get("channel", ""), p.get("channel_id", ""), manifest.get("video_id", ""))
        except Exception as e:  # noqa: BLE001 - one streamer failing doesn't stop the clip
            print(f"[voices] couldn't learn {p['handle']}'s voice: {str(e).splitlines()[0][:160]}", flush=True)
            person = None
        if person:
            ids.append(person["id"])
    return ids


def main() -> None:
    import argparse

    from .common import load_env
    load_env()
    ap = argparse.ArgumentParser(description="Learn a streamer's voice from their videos.")
    ap.add_argument("handles", nargs="+", help="YouTube handles, like @SakuraMiko")
    ap.add_argument("--again", action="store_true", help="sample again even if known")
    a = ap.parse_args()
    for h in a.handles:
        sample(h if h.startswith("@") else f"@{h}", force=a.again)


if __name__ == "__main__":
    main()
