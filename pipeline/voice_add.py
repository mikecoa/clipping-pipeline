"""Preview and append voice samples without blocking the local app."""
from __future__ import annotations

import re
import tempfile
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import numpy as np

from . import enroll, voices

PREVIEW_TTL = 15 * 60
_lock = threading.RLock()
_jobs: dict[str, dict] = {}
_previews: dict[str, dict] = {}


def parse_time(value: str | int | float | None) -> float:
    if value is None or str(value).strip() == "":
        return 0.0
    s = str(value).strip().lower()
    if re.fullmatch(r"\d+(?:\.\d+)?", s):
        return float(s)
    if re.fullmatch(r"(?:(?:\d+)h)?(?:(?:\d+)m)?(?:(?:\d+)s)?", s) and re.search(r"[hms]", s):
        parts = re.findall(r"(\d+)([hms])", s)
        if "".join(n + unit for n, unit in parts) == s:
            return float(sum(int(n) * {"h": 3600, "m": 60, "s": 1}[unit] for n, unit in parts))
    parts = s.split(":")
    if 2 <= len(parts) <= 3 and all(p.isdigit() for p in parts) and all(int(p) < 60 for p in parts[1:]):
        return float(sum(int(p) * 60 ** i for i, p in enumerate(reversed(parts))))
    raise ValueError("Start time must be seconds, 83:45, 1:23:45, or 1h2m3s.")


def video_request(url: str, start=None, seconds=None) -> tuple[str, float, float]:
    parsed = urlparse(url.strip())
    host = (parsed.hostname or "").lower()
    query = parse_qs(parsed.query)
    if host in ("youtube.com", "www.youtube.com", "m.youtube.com"):
        vid = query.get("v", [""])[0] if parsed.path == "/watch" else parsed.path.strip("/").split("/")[-1] if parsed.path.startswith(("/live/", "/shorts/")) else ""
    elif host in ("youtu.be", "www.youtu.be"):
        vid = parsed.path.strip("/")
    else:
        vid = ""
    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", vid):
        raise ValueError("Paste a YouTube video link.")
    at = parse_time(start if start is not None and str(start).strip() else query.get("t", query.get("start", [0]))[0])
    length = 45.0 if seconds is None or str(seconds).strip() == "" else parse_time(seconds)
    if not 0 <= at or not 1 <= length <= 180:
        raise ValueError("Start must be nonnegative and length must be 1–180 seconds.")
    return vid, at, length


def best_speaker(detection: dict, person: dict, use_main: bool = False) -> tuple[str, list, float | None, list]:
    candidates = []
    for speaker, duration in detection.get("talk", {}).items():
        turns = [t for t in detection.get("turns", []) if t[2] == speaker and t[3]
                 and t[1] - t[0] >= 1 and np.all(np.isfinite(t[3]))]
        emb = voices._unit(sum((voices._unit(t[3]) * (t[1] - t[0]) for t in turns),
                               np.zeros(len(turns[0][3]))) if turns else detection.get("embeddings", {}).get(speaker, []))
        if not emb.size or not np.any(emb):
            continue
        score = voices.score(emb, person) if person.get("samples") else None
        candidates.append((speaker, emb.round(5).tolist(), score, turns, duration))
    if not candidates:
        raise ValueError("No clear speech was found in that portion. Choose another time.")
    best = max(candidates, key=(lambda c: c[2]) if person.get("samples") else (lambda c: c[4]))
    threshold = voices._threshold()
    if person.get("samples") and best[2] < threshold:
        if not use_main:
            raise ValueError(f"No speaker matched {person['name']} (best {best[2]:.2f}; need {threshold:.2f}). Choose another time or confirm 'Use main voice anyway'.")
        best = max(candidates, key=lambda c: c[4])
    if not best[3]:
        raise ValueError("No long enough speech turns were found for this voice. Choose another time.")
    ranges = [[round(float(t[0]), 3), round(float(t[1]), 3)] for t in best[3]]
    return best[0], best[1], best[2], ranges


def _person(pid: str, lib: dict) -> dict:
    person = next((p for p in lib["people"] if p["id"] == pid), None)
    if not person:
        raise ValueError("Unknown person.")
    return person


def expire(now: float | None = None) -> None:
    now = time.time() if now is None else now
    with _lock:
        for token, preview in list(_previews.items()):
            if now >= preview["expires"]:
                preview["temp"].cleanup()
                del _previews[token]


def _prepare(pid: str, url: str, start=None, seconds=None, use_main=False) -> dict:
    from .fetch import probe
    from .speakers import diarize_file
    vid, at, length = video_request(url, start, seconds)
    lib = voices.load_library()
    person = _person(pid, lib)
    info = probe(f"https://www.youtube.com/watch?v={vid}")
    if info.get("duration") and at >= float(info["duration"]):
        raise ValueError("Start time is beyond the end of the video.")
    temp = tempfile.TemporaryDirectory(prefix="voice-preview-")
    try:
        audio = enroll._audio(vid, at, length, Path(temp.name) / "portion")
        if not audio:
            raise ValueError("Could not download that portion of the video.")
        detection = diarize_file(audio, audio.with_suffix(".wav"))
        speaker, emb, match, turns = best_speaker(detection, person, use_main)
        absolute = [[round(at + a, 3), round(at + b, 3)] for a, b in turns]
        longest = max(turns, key=lambda t: t[1] - t[0])
        from .captions import find_ffmpeg
        import subprocess
        preview_audio = Path(temp.name) / "preview.m4a"
        subprocess.run([find_ffmpeg(), "-v", "error", "-y", "-ss", str(longest[0]),
                        "-t", str(min(10, longest[1] - longest[0])), "-i", str(audio), "-vn",
                        "-c:a", "aac", "-b:a", "64k", str(preview_audio)], check=True)
        source = {"kind": "youtube", "video_id": vid, "title": info.get("title") or vid,
                  "start": round(at, 3), "ranges": absolute, "snippet_start": round(at + longest[0], 3),
                  "added_by": "user"}
        token = uuid.uuid4().hex
        entry = {"token": token, "person": pid, "embedding": emb, "source": source,
                 "audio": preview_audio, "temp": temp, "expires": time.time() + PREVIEW_TTL,
                 "match": match, "speaker": speaker}
        with _lock:
            expire()
            _previews[token] = entry
        return {"token": token, "source": source, "match": match, "speaker": speaker,
                "expires_in": PREVIEW_TTL}
    except Exception:
        temp.cleanup()
        raise


def preview_audio(token: str, pid: str) -> Path:
    expire()
    with _lock:
        entry = _previews.get(token)
        if not entry or entry["person"] != pid:
            raise ValueError("Preview expired. Prepare the sample again.")
        return entry["audio"]


def add(token: str, pid: str) -> dict:
    expire()
    with _lock:
        if _jobs.get(pid, {}).get("state") == "running":
            raise ValueError("A voice job is already running for this person.")
        entry = _previews.get(token)
        if not entry or entry["person"] != pid:
            raise ValueError("Preview expired. Prepare the sample again.")
        lib = voices.load_library()
        person = _person(pid, lib)
        if len(person.get("samples", [])) >= voices.MAX_SAMPLES:
            raise ValueError(f"{person['name']} has {voices.MAX_SAMPLES} samples. Remove one before adding another.")
        source = dict(entry["source"])
        source = voices.save_snippet(person, source, entry["audio"], 0, 10)
        voices.learn(person, entry["embedding"], source)
        voices.save_library(lib)
        entry["temp"].cleanup()
        del _previews[token]
        return {"people": voices.public(lib["people"]), "samples": voices.sample_details(person)}


def more(pid: str, progress=lambda message: None) -> dict:
    """Append samples from two unsampled channel videos."""
    from .speakers import diarize_file
    lib = voices.load_library()
    person = _person(pid, lib)
    handle = person.get("handle") or (f"channel/{person['channel_id']}" if person.get("channel_id") else "")
    if not handle:
        raise ValueError("This person has no saved YouTube handle or channel ID.")
    progress("Listing their channel…")
    channel = enroll._channel(handle)
    seen = set(person.get("sampled_from", [])) | {s.get("video_id") for s in voices._sources(person) if isinstance(s, dict)}
    picks = [e for e in channel.get("entries", []) if e["id"] not in seen and e["duration"] >= 240][:2]
    if not picks:
        raise ValueError("No more unsampled videos were found on their channel.")
    added = []
    with tempfile.TemporaryDirectory(prefix="voice-more-") as folder:
        for i, video in enumerate(picks, 1):
            at = min(video["duration"] * .3, max(0, video["duration"] - 45))
            progress(f"Downloading {i}/{len(picks)}: {video['title']}…")
            audio = enroll._audio(video["id"], at, 45, Path(folder) / f"portion{i}")
            if not audio:
                continue
            progress(f"Finding voices in {i}/{len(picks)}: {video['title']}…")
            try:
                _, emb, match, turns = best_speaker(diarize_file(audio, audio.with_suffix(".wav")), person)
            except ValueError:
                continue
            longest = max(turns, key=lambda t: t[1] - t[0])
            source = {"kind": "youtube", "video_id": video["id"], "title": video["title"],
                      "start": round(at, 3), "ranges": [[round(at+a, 3), round(at+b, 3)] for a, b in turns],
                      "snippet_start": round(at+longest[0], 3)}
            source = voices.save_snippet(person, source, audio, *longest)
            voices.learn(person, emb, source)
            person.setdefault("sampled_from", []).append(video["id"])
            added.append({"video_id": video["id"], "title": video["title"], "match": round(match, 2)})
    if not added:
        raise ValueError("No matching voice was found in those videos. Try Add from a video at a known speaking time.")
    voices.save_library(lib)
    return {"people": voices.public(lib["people"]), "samples": voices.sample_details(person), "added": added}


def start(pid: str, kind: str, **kwargs) -> dict:
    with _lock:
        expire()
        if _jobs.get(pid, {}).get("state") == "running":
            raise ValueError("A voice job is already running for this person.")
        person = _person(pid, voices.load_library())
        if kind == "preview" and len(person.get("samples", [])) >= voices.MAX_SAMPLES:
            raise ValueError(f"{person['name']} has {voices.MAX_SAMPLES} samples. Remove one before adding another.")
        if kind == "more" and len(person.get("samples", [])) >= voices.MAX_SAMPLES and all(
                isinstance(s, dict) and s.get("added_by") == "user" for s in voices._sources(person)):
            raise ValueError(f"{person['name']} has {voices.MAX_SAMPLES} samples. Remove one before adding another.")
        job = {"state": "running", "message": "Starting…", "started": time.time()}
        _jobs[pid] = job
    def run():
        try:
            def progress(message):
                with _lock:
                    job["message"] = message
            if kind == "preview":
                progress("Downloading video portion and finding voices…")
                result = _prepare(pid, **kwargs)
            else:
                result = more(pid, progress)
            with _lock:
                job.update(state="done", message="Ready", result=result)
        except Exception as exc:
            with _lock:
                job.update(state="error", message=str(exc).splitlines()[0][:300])
    threading.Thread(target=run, daemon=True).start()
    return status(pid)


def status(pid: str) -> dict:
    with _lock:
        return dict(_jobs.get(pid, {"state": "idle", "message": ""}))
