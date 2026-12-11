"""Learn streamers' voices from their own videos, for named-voice captions.

When a clip is made with a color per voice (CAPTION_SPEAKERS=voices), the people
of its video are its streamer and the streamers tagged in its description
(@handles). Anyone the voice library (voices.py) hasn't sampled yet is sampled
once, from their own channel:

1. their latest streams (yt-dlp's channel listing, no download), then two short
   portions (ENROLL_SECONDS, 45 s) of each of up to ENROLL_VIDEOS (4), fetched
   side by side;
2. speaker detection on each portion; a portion where one voice does most of the
   talking is a solo stretch, and the voice whose solo stretches recur across
   their videos is theirs (collab partners and game voices change from stream to
   stream, and stretches with several people talking are left out, so a collab
   doesn't blur the voice-print);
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
        out["entries"] += [{"id": e["id"], "title": e.get("title") or e["id"],
                            "duration": e.get("duration") or 0} for e in entries]
        if sum(1 for e in out["entries"] if e["duration"] >= 900) >= 3:
            break
    return out


class _Quiet:
    def debug(self, msg): pass
    def warning(self, msg): pass
    def error(self, msg): pass


def _audio(video_id: str, start: float, seconds: float, path: Path) -> Path | None:
    """start..start+seconds of the video's audio, saved as path (any extension)."""
    import yt_dlp

    from .fetch import _section_opts
    have = [f for f in path.parent.glob(f"{path.name}.*") if f.suffix != ".part" and not f.name.endswith(".json")]
    if have:
        return have[0]
    opts = {**_section_opts(), "format": "bestaudio[ext=m4a]/bestaudio", "quiet": True, "no_warnings": True,
            "outtmpl": str(path) + ".%(ext)s", "writeinfojson": False, "logger": _Quiet(),
            "download_ranges": yt_dlp.utils.download_range_func(None, [(start, start + seconds)])}
    opts.pop("merge_output_format", None)
    opts.pop("format_sort", None)
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(f"https://www.youtube.com/watch?v={video_id}", download=True)
    except Exception as e:  # noqa: BLE001 - members-only, removed, …: the other portions still count
        print(f"[voices]   skipped {video_id}: {str(e).splitlines()[0][:120]}", flush=True)
        return None
    reqs = (info or {}).get("requested_downloads") or []
    got = Path(reqs[0]["filepath"]) if reqs and reqs[0].get("filepath") else None
    return got if got and got.exists() else None


def main_voice(d: dict) -> list | None:
    """The voice-print of whoever does most of the talking in a portion, if one
    person clearly does (a solo stretch); None for a conversation or silence."""
    if not d["talk"]:
        return None
    total = sum(d["talk"].values())
    spk = max(d["talk"], key=d["talk"].get)
    if d["talk"][spk] < 12 or d["talk"][spk] / total < .6:
        return None
    turns = [voices._unit(t[3]) * (t[1] - t[0]) for t in d["turns"]
             if t[2] == spk and t[3] and t[1] - t[0] >= 1.0 and np.all(np.isfinite(t[3]))]
    if turns:
        return voices._unit(np.sum(turns, axis=0))
    emb = d["embeddings"].get(spk)
    return voices._unit(emb) if emb and np.all(np.isfinite(emb)) else None


def recurring_voice(portions: list[tuple[str, dict]], threshold: float,
                    with_indices: bool = False) -> tuple | None:
    """The voice that does most of the talking in the most of their videos (each
    portion is (video id, speaker detection)): its voice-prints, one per portion,
    and how it was found; None if no voice clearly recurs. Collab partners and
    game voices change from video to video; the streamer doesn't."""
    cands = [(i, vid, v) for i, (vid, d) in enumerate(portions) if (v := main_voice(d)) is not None]
    best, best_n = [], 0
    for _, vid, v in cands:
        same = [(i, o_vid, o) for i, o_vid, o in cands if float(v @ o) >= threshold]
        n = len({o_vid for _, o_vid, _ in same})
        if n > best_n or (n == best_n and len(same) > len(best)):
            best, best_n = same, n
    videos = {vid for vid, _ in portions}
    if not best or (best_n < 2 and not (len(videos) == 1 and len(best) >= 2)):
        return None
    result = ([o for _, _, o in best],
              f"in {best_n} of {len(videos)} of their videos ({len(best)} solo stretches)")
    return (*result, [i for i, _, _ in best]) if with_indices else result


def _used_turns(d: dict) -> list[list[float]]:
    """The same speaker turns that contribute to main_voice's embedding."""
    if not d.get("talk"):
        return []
    spk = max(d["talk"], key=d["talk"].get)
    return [[round(float(t[0]), 3), round(float(t[1]), 3)] for t in d["turns"]
            if t[2] == spk and t[3] and t[1] - t[0] >= 1.0 and np.all(np.isfinite(t[3]))]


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
    want = int(env("ENROLL_VIDEOS", "4"))
    picks = [e for e in ch["entries"] if e["duration"] >= 900 and e["id"] != skip_video][:want]
    if not picks:
        picks = [e for e in ch["entries"] if e["duration"] >= 240 and e["id"] != skip_video][:1]
    folder = WORK / "_voices" / re.sub(r"[^\w.-]", "_", handle.lstrip("@"))
    folder.mkdir(parents=True, exist_ok=True)
    # a few short portions of each video, fetched side by side (YouTube sends this audio
    # at about real-time speed, so many small pieces at once is much quicker)
    seconds = float(env("ENROLL_SECONDS", "45"))
    jobs = [(e["id"], e["duration"] * frac, folder / f"{e['id']}_{int(frac * 100)}")
            for e in picks for frac in (.3, .6)]
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(8) as pool:
        got = list(pool.map(lambda j: (j[0], j[1], _audio(j[0], j[1], seconds, j[2])), jobs))
    portions, portion_meta, used = [], [], []
    titles = {e["id"]: e.get("title") or e["id"] for e in picks}
    for vid, start, audio in got:
        if not audio:
            continue
        cache = audio.with_suffix(".speakers.json")
        if cache.exists():
            d = json.loads(cache.read_text(encoding="utf-8"))
        else:
            d = diarize_file(audio, audio.with_suffix(".wav"))
            cache.write_text(json.dumps(d), encoding="utf-8")
        portions.append((vid, d))
        portion_meta.append((start, audio))
        if vid not in used:
            used.append(vid)
    found = recurring_voice(portions, voices._threshold(), with_indices=True) if portions else None
    if not found:
        return _skip(lib, handle, person, "no voice that's clearly theirs in their latest videos")
    prints, how, indices = found
    if not person:  # a person you named from a clip before, with this voice
        loose = [p for p in people if not p.get("handle") and not p.get("sampled_from")]
        mean = voices._unit(np.mean(prints, axis=0))
        person = max(loose, key=lambda p: voices.score(mean, p), default=None)
        if person and voices.score(mean, person) < voices._threshold():
            person = None
    if not person:
        person = voices.new_person(people, ch["channel"] or handle)
    person.update(handle=handle, channel_id=ch["channel_id"], channel=ch["channel"] or person.get("channel", ""),
                  sampled_from=list(dict.fromkeys(person.get("sampled_from", []) + used)))
    # their own solo stretches are their voice; samples from before that don't sound
    # like it (learned from a collab, say) are dropped
    mean = voices._unit(np.mean(prints, axis=0))
    old_sources = voices._sources(person)
    old = [(x, old_sources[i]) for i, x in enumerate(person.get("samples", []))
           if (isinstance(old_sources[i], dict) and old_sources[i].get("added_by") == "user")
           or (i >= int(person.get("core_samples", 0)) and float(voices._unit(x) @ mean) >= voices._threshold())]
    new_samples, new_sources = [], []
    for embedding, index in zip(prints[:6], indices[:6]):
        vid, detection = portions[index]
        start, audio = portion_meta[index]
        turns = _used_turns(detection)
        ranges = [[round(start + a, 2), round(start + b, 2)] for a, b in turns]
        source = {"kind": "youtube", "video_id": vid, "title": titles[vid],
                  "start": round(start, 2), "ranges": ranges}
        if turns:
            longest = max(turns, key=lambda t: t[1] - t[0])
            source["snippet_start"] = round(start + longest[0], 2)
            source = voices.save_snippet(person, source, audio, *longest)
        new_samples.append(voices._unit(embedding).round(5).tolist())
        new_sources.append(source)
    voices.set_samples(person, new_samples + [x for x, _ in old],
                       new_sources + [s for _, s in old], len(new_samples))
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
    ap.add_argument("--add", metavar="URL", help="preview and add a sample from this video")
    ap.add_argument("--start", help="start time in seconds or HH:MM:SS (URL &t= also works)")
    ap.add_argument("--seconds", type=float, help="portion length, 1–180 seconds (default 45)")
    ap.add_argument("--more", action="store_true", help="append samples from two unsampled channel videos")
    a = ap.parse_args()
    if (a.add or a.more) and len(a.handles) != 1:
        ap.error("--add and --more require one handle")
    if a.add and a.more:
        ap.error("choose --add or --more")
    for h in a.handles:
        handle = h if h.startswith("@") else f"@{h}"
        if a.add or a.more:
            from . import voice_add
            person = voices.find_person(voices.load_people(), handle)
            if not person:
                ap.error(f"{handle} is not in the voice library; learn it first")
            if a.more:
                result = voice_add.more(person["id"], print)
                print(f"Added {len(result['added'])} sample(s) to {person['name']}.")
            else:
                try:
                    preview = voice_add._prepare(person["id"], a.add, a.start, a.seconds)
                except ValueError as e:
                    if "No speaker matched" not in str(e):
                        raise
                    print(e)
                    if input("Use the main voice anyway? [y/N] ").strip().lower() != "y":
                        continue
                    preview = voice_add._prepare(person["id"], a.add, a.start, a.seconds, True)
                print(f"Preview: {preview['source']['title']} at {preview['source']['snippet_start']:.1f}s; "
                      f"match {preview['match'] if preview['match'] is not None else 'new voice'}")
                print(f"Listen to: {voice_add.preview_audio(preview['token'], person['id'])}")
                if input("Add this exact sample? [y/N] ").strip().lower() == "y":
                    voice_add.add(preview["token"], person["id"])
                    print("Sample added.")
        else:
            sample(handle, force=a.again)


if __name__ == "__main__":
    main()
