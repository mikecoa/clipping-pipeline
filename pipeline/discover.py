"""Find other clippers' clips of a streamer, and the exact source video and
timestamps of each clip, so you can make your own version.

How a clip's source is found:
1. Videos linked in the clip's description (compilations usually list their
   source streams, without timestamps). If none are linked, the streamer's
   recent videos and streams before the clip was posted.
2. The clip's words (YouTube's auto captions, with a time per word) are matched
   against each candidate's captions: runs of the same three words in a row at a
   steady time offset are the same moment. A compilation turns into several
   parts, each with its own source and start/end, even from different streams.

Nothing is downloaded: only captions and video details. Everything is cached in
work/_discover, so a clip is only worked out once.
"""
from __future__ import annotations

import json
import re
import subprocess
import tempfile
import time
import urllib.parse
from collections import Counter, defaultdict
from pathlib import Path

from .common import WORK, env

CACHE = WORK / "_discover"
LINK = re.compile(r"(?:youtube\.com/(?:watch\?v=|live/|shorts/)|youtu\.be/)([\w-]{11})([^\s]*)")
TIKTOK_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
             "(KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36")


# --- small helpers -----------------------------------------------------------
def _flat_opts(limit: int = 60) -> dict:
    from .fetch import _section_opts
    return {**_section_opts(), "quiet": True, "no_warnings": True, "extract_flat": "in_playlist",
            "ignoreerrors": True, "playlistend": limit}


def _flat(url: str, limit: int = 60) -> list[dict]:
    import yt_dlp
    with yt_dlp.YoutubeDL(_flat_opts(limit)) as y:
        r = y.extract_info(url, download=False) or {}
    return [e for e in r.get("entries") or [] if e and e.get("id")]


def _cached(kind: str, key: str, max_age: float | None, make):
    name = re.sub(r"[^\w.-]", "_", key)[:120]
    path = CACHE / kind / f"{name}.json"
    if path.exists() and (max_age is None or time.time() - path.stat().st_mtime < max_age):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            pass
    data = make()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return data


def _norm(word: str) -> str:
    return re.sub(r"[^\w]+", "", word.lower())


def _channel_url(url_or_handle: str) -> str:
    s = url_or_handle.strip()
    if s.startswith("@"):
        return f"https://www.youtube.com/{s}"
    if not s.startswith("http"):
        return f"https://www.youtube.com/@{s}"
    return re.sub(r"/(shorts|videos|streams|featured|about)/?$", "", s.rstrip("/"))


# --- video details and words -------------------------------------------------
def details(video_id: str) -> dict:
    """Title, channel, date, length, description links and caption words of a
    video, cached (a finished video doesn't change)."""
    def make():
        from .fetch import probe
        from .titles import _pick_track
        info = probe(f"https://www.youtube.com/watch?v={video_id}")
        links = []
        for vid, rest in LINK.findall(info.get("description") or ""):
            if vid == video_id or any(l["id"] == vid for l in links):
                continue
            m = re.search(r"[?&#]t=(?:(\d+)h)?(?:(\d+)m)?(\d+)s?", rest)
            t = (int(m.group(1) or 0) * 3600 + int(m.group(2) or 0) * 60 + int(m.group(3))) if m else None
            links.append({"id": vid, "t": t})
        return {
            "id": info["id"], "title": info.get("title") or "", "channel": info.get("channel") or "",
            "channel_url": info.get("channel_url") or "", "channel_id": info.get("channel_id") or "",
            "upload_date": info.get("upload_date") or "", "timestamp": info.get("timestamp")
            or info.get("release_timestamp"), "duration": float(info.get("duration") or 0),
            "views": info.get("view_count"), "links": links,
            "live": info.get("was_live") or info.get("live_status") in ("was_live", "post_live"),
            "words": _words(info, _pick_track(info)),
        }
    # YouTube often generates captions hours after a video first appears. An
    # empty transcript cached at upload time must not permanently exclude that
    # source from future matching.
    max_age = None
    cache_path = CACHE / "videos" / f"{video_id}.json"
    try:
        cached = json.loads(cache_path.read_text(encoding="utf-8"))
        if not cached.get("words"):
            max_age = 6 * 3600
    except (OSError, ValueError):
        max_age = 0
    return _cached("videos", video_id, max_age, make)


def _words(info: dict, track: list[dict] | None) -> list[list]:
    """[[seconds, word], ...] from YouTube's json3 captions (a time per word)."""
    import yt_dlp
    from .fetch import _section_opts
    fmt = next((f for f in track or [] if f.get("ext") == "json3"), None)
    if not fmt:
        return []
    with yt_dlp.YoutubeDL({**_section_opts(), "quiet": True, "no_warnings": True}) as y:
        data = json.loads(y.urlopen(fmt["url"]).read().decode("utf-8"))
    out = []
    for ev in data.get("events", []):
        base = ev.get("tStartMs", 0)
        for s in ev.get("segs") or []:
            for w in (s.get("utf8") or "").split():
                n = _norm(w)
                if n:
                    out.append([round((base + s.get("tOffsetMs", 0)) / 1000, 2), n])
    return out


def embeddable(video_id: str) -> bool:
    """Whether YouTube plays this video in an embedded player (age-restricted and
    embed-blocked videos don't). Cached; a finished video doesn't change."""
    def make():
        from .fetch import probe
        try:
            info = probe(f"https://www.youtube.com/watch?v={video_id}")
        except RuntimeError as e:
            if "age-restricted" in str(e):  # refused for age: YouTube won't embed it either
                return {"ok": False}
            raise
        return {"ok": int(info.get("age_limit") or 0) < 18 and info.get("playable_in_embed") is not False}
    return bool(_cached("embed", video_id, None, make)["ok"])


# --- matching ----------------------------------------------------------------
N = 3  # words in a row that must match


def match(clip: dict, sources: list[dict]) -> list[dict]:
    """The parts of `clip` found in `sources` (details() dicts), in clip order:
    {source_id, clip_start, clip_end, start, end, score}."""
    cw = clip["words"]
    if len(cw) < N + 2:
        return []
    index: dict[tuple, list[tuple[str, float]]] = defaultdict(list)
    for s in sources:
        w = s["words"]
        for i in range(len(w) - N + 1):
            index[tuple(x[1] for x in w[i:i + N])].append((s["id"], w[i][0]))
    # every clip word votes for (source, offset = source time - clip time)
    hits: list[list[tuple[str, float]]] = []
    votes: Counter = Counter()
    for i in range(len(cw) - N + 1):
        found = index.get(tuple(x[1] for x in cw[i:i + N]), [])
        if len(found) > 25:  # a phrase said all the time ("ya ya ya"): no information
            found = []
        h = [(sid, t - cw[i][0]) for sid, t in found]
        hits.append(h)
        for sid, off in h:
            votes[(sid, round(off / 3))] += 1
    hits += [[]] * (N - 1)
    # strong offsets: neighbouring 3-second bins added together
    def weight(sid: str, off: float) -> int:
        b = round(off / 3)
        return votes[(sid, b - 1)] + votes[(sid, b)] + votes[(sid, b + 1)]

    labels: list[tuple[str, float] | None] = []
    for h in hits:
        best = max(h, key=lambda x: weight(*x), default=None)
        labels.append(best if best and weight(*best) >= 4 else None)
    # runs of words with the same source and (almost) the same offset
    runs: list[dict] = []
    for i, lab in enumerate(labels):
        if lab is None:
            continue
        t = cw[i][0]
        r = runs[-1] if runs else None
        if r and r["sid"] == lab[0] and abs(lab[1] - r["off"]) < 4 and t - r["t1"] < 12:
            r["t1"], r["n"], r["offs"] = t, r["n"] + 1, r["offs"] + [lab[1]]
        else:
            runs.append({"sid": lab[0], "off": lab[1], "offs": [lab[1]], "t0": t, "t1": t, "n": 1})
    runs = [r for r in runs if r["n"] >= 3]
    for r in runs:
        r["off"] = sorted(r["offs"])[len(r["offs"]) // 2]
    # runs of the same source close together are one part with jump cuts
    parts: list[dict] = []
    for r in runs:
        p = parts[-1] if parts else None
        jump = (r["off"] - p["off1"]) if p else 0
        if p and p["sid"] == r["sid"] and -4 <= jump <= 60 and r["t0"] - p["t1"] < 15:
            p.update(t1=r["t1"], off1=r["off"], n=p["n"] + r["n"])
        else:
            parts.append({"sid": r["sid"], "t0": r["t0"], "t1": r["t1"], "off0": r["off"],
                          "off1": r["off"], "n": r["n"]})
    # words only cover speech: widen each part a little towards its neighbours
    dur = float(clip.get("duration") or (cw[-1][0] + 1))
    out = []
    for k, p in enumerate(parts):
        lo = parts[k - 1]["t1"] if k else 0.0
        hi = parts[k + 1]["t0"] if k + 1 < len(parts) else dur
        c0 = max(lo + (p["t0"] - lo) / 2, p["t0"] - 3) if k else max(0.0, p["t0"] - 3)
        c1 = min(p["t1"] + (hi - p["t1"]) / 2, p["t1"] + 4)
        spoken = sum(1 for t, _ in cw if p["t0"] <= t <= p["t1"]) or 1
        # 2 s spare on both ends: a clipper may have cut inside the moment
        out.append({"source_id": p["sid"], "clip_start": round(c0, 1), "clip_end": round(c1, 1),
                    "start": round(max(0.0, c0 + p["off0"] - 2), 1), "end": round(c1 + p["off1"] + 2, 1),
                    "score": round(min(1.0, p["n"] / spoken), 2)})
    return out


# --- the title written on the clip itself (read by the local Ollama model) ----
TITLE_PROMPT = (
    "This is a frame from a short gaming clip made by a fan channel. Is there a title written on it by "
    "the editor (large text, often in a box or with a thick outline, usually near the top or middle)? "
    "Ignore speech subtitles at the bottom, game text and HUD, watermarks and channel names. Reply as "
    'JSON: {"title": "<the exact text, on one line>"} or {"title": ""} if there is none.')


def _ask_frame(jpg: bytes) -> str:
    import base64
    import urllib.request
    base = env("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
    body = {"model": env("OLLAMA_VISION_MODEL", env("OLLAMA_MODEL", "gemma4:12b")), "stream": False,
            "think": False, "format": "json", "keep_alive": "2m",
            "messages": [{"role": "user", "content": TITLE_PROMPT,
                          "images": [base64.b64encode(jpg).decode()]}]}
    req = urllib.request.Request(f"{base}/api/chat", json.dumps(body).encode("utf-8"),
                                 {"Content-Type": "application/json"})
    for attempt in (1, 2):  # the first request after loading the model sometimes fails
        try:
            with urllib.request.urlopen(req, timeout=240) as r:
                reply = json.loads(r.read().decode("utf-8"))["message"]["content"]
            break
        except Exception:  # noqa: BLE001
            if attempt == 2:
                raise
            time.sleep(3)
    try:
        title = str(json.loads(reply).get("title") or "")
    except (ValueError, AttributeError):
        title = ""
    title = " ".join(title.split()).strip(" \"'“”")
    return "" if title.lower() in ("none", "null", "n/a") else title[:120]


def frame_titles(video_id: str, times: list[float], log=print) -> dict[str, str]:
    """{"<seconds>": title} for frames of the clip at `times`, cached. Only single
    frames are fetched (ffmpeg reads just those bytes), nothing is downloaded."""
    import subprocess
    import tempfile

    from .captions import find_ffmpeg
    from .fetch import probe
    path = CACHE / "overlay" / f"{video_id}.json"
    done = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    todo = [t for t in times if f"{t:.1f}" not in done]
    if todo:
        info = probe(f"https://www.youtube.com/watch?v={video_id}")
        fmts = [f for f in info.get("formats") or [] if f.get("vcodec") not in (None, "none") and f.get("url")
                and str(f.get("protocol", "")).startswith("http")]
        # sharp enough to read text, small enough to be quick; H.264 decodes anywhere
        good = [f for f in fmts if (f.get("height") or 0) >= 640] or fmts
        if not good:
            return {}
        f = min(good, key=lambda f: ((f.get("height") or 9999), "avc" not in str(f.get("vcodec"))))
        ua = (f.get("http_headers") or {}).get("User-Agent", "Mozilla/5.0")
        with tempfile.TemporaryDirectory() as tmp:
            for k, t in enumerate(todo, 1):
                log(f"  reading the title in the clip ({k}/{len(todo)})")
                jpg = Path(tmp) / "f.jpg"
                try:
                    subprocess.run([find_ffmpeg(), "-y", "-loglevel", "error", "-user_agent", ua,
                                    "-ss", f"{t:.2f}", "-i", f["url"], "-frames:v", "1", "-q:v", "3",
                                    str(jpg)], check=True, timeout=90, capture_output=True)
                    done[f"{t:.1f}"] = _ask_frame(jpg.read_bytes())
                except Exception as e:  # noqa: BLE001  Ollama off, frame failed
                    log(f"  couldn't read the title: {str(e)[:120]}")
                    break
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(done, ensure_ascii=False), encoding="utf-8")
    return {k: v for k, v in done.items() if float(k) in {float(f"{t:.1f}") for t in times}}


# --- candidates and the whole search -----------------------------------------
def _recent_uploads(channel_url: str, before: float | None, limit: int, log,
                    days: int = 90) -> list[str]:
    """Recent channel video ids before `before`, with enough history for old clips."""
    ids: list[str] = []
    for tab in ("streams", "videos"):
        try:
            ids += [e["id"] for e in _cached("tabs", f"{channel_url}/{tab}", 3 * 3600,
                                             lambda t=tab: _flat(f"{channel_url}/{t}", 25))]
        except Exception as e:  # noqa: BLE001  no such tab
            log(f"  {tab}: {e}")
    out = []
    for vid in dict.fromkeys(ids):
        try:
            d = details(vid)
        except RuntimeError:
            continue
        ts = d.get("timestamp")
        if before and ts and ts > before + 3600:
            continue  # posted after the clip
        if before and ts and ts < before - days * 86400:
            continue
        if d["words"]:
            out.append(vid)
        if len(out) >= limit:
            break
    return out


def _search_channel_sources(channel_url: str, query: str, before: float | None,
                            min_duration: float = 0, limit: int = 40) -> list[str]:
    """Find older source uploads by topic, restricted to the chosen YouTube channel."""
    try:
        entries = _flat(f"{channel_url}/videos", 1)
        channel_id = next((e.get("channel_id") for e in entries if e.get("channel_id")), "")
        if not channel_id:
            m = re.search(r"/channel/(UC[\w-]{22})", channel_url)
            channel_id = m.group(1) if m else ""
        if not channel_id:
            return []  # never let a failed channel lookup fall back to global results
        channel_name = next((e.get("channel") or e.get("uploader") for e in entries
                             if e.get("channel") or e.get("uploader")), "")
        query = " ".join(x for x in (channel_name, query) if x).strip()
        if not query:
            return []
        results = _cached("search", f"source-search:{channel_id}:{query}", 2 * 3600,
                          lambda: _flat(f"ytsearch{limit}:{query}", limit))
        ids = []
        for e in results:
            if channel_id and e.get("channel_id") != channel_id:
                continue
            if float(e.get("duration") or 0) <= min_duration:
                continue
            ts = e.get("timestamp") or e.get("release_timestamp")
            date = e.get("upload_date")
            if not ts and date and re.fullmatch(r"\d{8}", date):
                ts = time.mktime(time.strptime(date, "%Y%m%d"))
            if before and ts and ts > before + 3600:
                continue
            ids.append(e["id"])
        return ids
    except Exception:  # noqa: BLE001  channel search is an optional fallback
        return []


def _asr_words(url: str, cache_key: str, log=print) -> list[list]:
    """Locally transcribe a short clip when its host has no usable captions."""
    cache = CACHE / "transcripts" / f"{cache_key}.json"
    if cache.exists():
        try:
            return json.loads(cache.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
    from .captions import find_ffmpeg
    from .fetch import _section_opts
    import yt_dlp

    with tempfile.TemporaryDirectory(prefix="discover-") as tmp:
        base = Path(tmp) / "clip.%(ext)s"
        opts = {**_section_opts(), "quiet": True, "no_warnings": True,
                "format": "bestaudio/best", "outtmpl": str(base), "overwrites": True}
        if "tiktok.com/" in url.lower():
            opts["http_headers"] = {**opts.get("http_headers", {}), "User-Agent": TIKTOK_UA}
        with yt_dlp.YoutubeDL(opts) as y:
            y.download([url])
        media = next((p for p in Path(tmp).glob("clip.*") if p.stem == "clip" and p.suffix != ".part"), None)
        if not media:
            raise RuntimeError("TikTok did not provide a downloadable audio track.")
        wav = Path(tmp) / "clip.wav"
        subprocess.run([find_ffmpeg(), "-y", "-loglevel", "error", "-i", str(media),
                        "-vn", "-ac", "1", "-ar", "16000", str(wav)],
                       check=True, timeout=180, capture_output=True)
        # On Windows, torch must be loaded before faster-whisper so CUDA libraries resolve.
        import torch
        from faster_whisper import WhisperModel
        cuda = torch.cuda.is_available()
        model_size = env("WHISPER_MODEL", "auto")
        if model_size == "auto":
            model_size = "large-v3" if cuda else "small"
        log(f"  transcribing the clip locally with Whisper {model_size}")
        model = WhisperModel(model_size, device="cuda" if cuda else "cpu",
                             compute_type="float16" if cuda else "int8")
        prompt = env("TRANSCRIBE_PROMPT", "").strip() or None
        segments, _ = model.transcribe(str(wav), word_timestamps=True, vad_filter=True,
                                       initial_prompt=prompt)
        words = [[round(w.start, 2), n] for seg in segments for w in (seg.words or [])
                 if (n := _norm(w.word))]
        del model
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(words, ensure_ascii=False), encoding="utf-8")
    return words


def find_source(video_id: str, streamer_url: str = "", log=print) -> dict:
    """The clip's details plus `parts` (see match), with each part's source title."""
    clip = details(video_id)
    result = {k: clip[k] for k in ("id", "title", "channel", "duration", "views", "upload_date")}
    result.update(parts=[], note="")
    if not clip["words"]:
        try:
            log("  the clip has no captions: using local Whisper transcription")
            clip["words"] = _asr_words(f"https://www.youtube.com/watch?v={video_id}", video_id, log)
        except Exception as e:  # noqa: BLE001
            result["note"] = f"This clip has no captions and local transcription failed: {str(e)[:180]}"
            _read_titles(result, log)
            return result
    if len(clip["words"]) < N + 2:
        result["note"] = "Not enough recognizable speech in this clip to match a source."
        _read_titles(result, log)
        return result
    cands = [l["id"] for l in clip["links"]][:12]
    via = "linked in the description"
    if streamer_url:
        log("  checking recent streams and searching the selected channel by topic")
        base = _channel_url(streamer_url)
        cands += _recent_uploads(base, clip.get("timestamp"),
                                 max(24, int(env("DISCOVER_CANDIDATES", "24"))), log, days=180)
        tokens = [_norm(w) for w in re.findall(r"[\w]+", clip["title"].lower())]
        if "gta" in tokens and any(t in tokens for t in ("vi", "6")):
            topic = "GTA VI"
        else:
            common = {"momen", "kocak", "lucu", "windah", "basudara", "short", "shorts", "clip", "clips",
                      "part", "gameplay", "episode", "the", "dan", "yang", "di", "ini", "itu"}
            topic = " ".join(dict.fromkeys(t for t in tokens if len(t) > 2 and t not in common))[:80]
        cands += _search_channel_sources(base, topic, clip.get("timestamp"), clip["duration"], limit=25)
        via = "the streamer's recent streams"
    cands = list(dict.fromkeys(cands))[:50]
    sources = []
    for vid in cands:
        try:
            d = details(vid)
        except RuntimeError as e:
            log(f"  {vid}: {e}")
            continue
        if d["words"] and d["duration"] > clip["duration"]:
            sources.append(d)
    if not sources:
        result["note"] = ("No source video to compare with: none linked in the description"
                          + ("" if streamer_url else ", and no streamer channel set") + ".")
        _read_titles(result, log)
        return result
    parts = match(clip, sources)
    titles = {s["id"]: s for s in sources}
    for p in parts:
        s = titles[p["source_id"]]
        p.update(source_title=s["title"], source_channel=s["channel"], source_duration=s["duration"])
    result["parts"] = parts
    if not parts:
        result["note"] = f"No matching moment found in {len(sources)} video(s) {via}."
    _read_titles(result, log)
    return result


def tiktok_source(url: str, streamer_url: str, log=print) -> dict:
    """Match a TikTok clip's audio against a streamer's YouTube captions."""
    import yt_dlp
    if not re.search(r"(?:www\.)?tiktok\.com/", url, re.I):
        raise ValueError("Paste a TikTok video link.")
    opts = {**_flat_opts(1), "extract_flat": False, "skip_download": True,
            "http_headers": {"User-Agent": TIKTOK_UA}}
    with yt_dlp.YoutubeDL(opts) as y:
        info = y.extract_info(url, download=False) or {}
    clip_id = str(info.get("id") or "")
    if not re.fullmatch(r"\d{15,22}", clip_id):
        raise RuntimeError("Couldn't read this TikTok video's details. Check that the link is public.")
    title = str(info.get("title") or "")
    duration = float(info.get("duration") or 0)
    timestamp = info.get("release_timestamp") or info.get("timestamp")
    words = _asr_words(url, f"tiktok-{clip_id}", log)
    if len(words) < N + 2:
        raise RuntimeError("There isn't enough clear speech in this TikTok clip to find a match.")
    tags = [t.lower() for t in re.findall(r"#([\w]+)", title)]
    query_words = [w for w in re.findall(r"[\w]+", title.lower())
                   if len(w) > 2 and w not in {"windah", "basudara", "jir", "bang", "di", "dan", "yang", "the",
                                               "anaknya", "muncul", "satu", "universitas", "dengan", "ini", "itu"}]
    topics = []
    if any(t in ("gtavi", "gta6", "gta") for t in tags) or "gta vi" in title.lower() or "gta 6" in title.lower():
        topics.append("GTA VI")
    topics.extend(t for t in tags if t not in ("duniagames", "windahbasudara", "gtavi", "gta6", "gta"))
    query = " ".join(dict.fromkeys((topics + query_words)[:6]))
    candidates: list[str] = []
    if streamer_url:
        base = _channel_url(streamer_url)
        candidates.extend(_recent_uploads(base, timestamp, max(24, int(env("DISCOVER_CANDIDATES", "24"))), log,
                                          days=180))
        # Also search the channel by words from the TikTok caption: older streams can
        # fall outside a channel's first page of recent uploads.
        candidates.extend(_search_channel_sources(base, query, timestamp, duration, limit=40))
    else:
        raise ValueError("Choose the streamer and set their YouTube channel first.")
    candidates = list(dict.fromkeys(candidates))[:50]
    found = []
    clip = {"duration": duration, "words": words}
    for k, video_id in enumerate(candidates, 1):
        log(f"  checking YouTube source {k} of {len(candidates)}")
        try:
            source = details(video_id)
        except Exception as e:  # noqa: BLE001
            log(f"  {video_id}: {str(e)[:100]}")
            continue
        if source["duration"] <= duration or not source["words"]:
            continue
        if timestamp and source.get("timestamp") and source["timestamp"] > timestamp + 3600:
            continue
        for part in match(clip, [source]):
            part.update(source_title=source["title"], source_channel=source["channel"],
                        source_duration=source["duration"])
            found.append({"source_id": video_id, "source_title": source["title"],
                          "source_channel": source["channel"], "start": part["start"],
                          "end": part["end"], "score": part["score"]})
    found.sort(key=lambda x: (-x["score"], -(x["end"] - x["start"])))
    return {"id": clip_id, "title": title, "channel": info.get("channel") or info.get("uploader") or "TikTok",
            "duration": duration, "checked": len(candidates), "matches": found[:8],
            "note": "" if found else "No transcript match yet. Check the selected streamer channel and try refreshing; this TikTok may have little clear speech or its source video may lack captions."}


def _read_titles(result: dict, log) -> None:
    """The title written on the clip at the start of each moment (shown in the
    first seconds), so your version can reuse it. Off with DISCOVER_READ_TITLES=0."""
    if env("DISCOVER_READ_TITLES", "1") != "1":
        return
    parts = result["parts"][:30]
    at = lambda p: round(min(p["clip_end"], p["clip_start"] + 3.5) - 1.5, 1)  # ~2 s into the moment
    times = [at(p) for p in parts] or [1.5]
    try:
        found = frame_titles(result["id"], times, log)
    except Exception as e:  # noqa: BLE001  YouTube refused the frame
        log(f"  couldn't read the titles: {str(e)[:120]}")
        return
    for p in parts:
        p["overlay_title"] = found.get(f"{at(p):.1f}", "")
    result["overlay_title"] = found.get(f"{times[0]:.1f}", "")


def find_source_cached(video_id: str, streamer_url: str = "", refresh: bool = False, log=print) -> dict:
    path = CACHE / "sources" / f"{video_id}.json"
    if path.exists() and not refresh:
        return json.loads(path.read_text(encoding="utf-8"))
    r = find_source(video_id, streamer_url, log)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(r, ensure_ascii=False), encoding="utf-8")
    return r


# --- the other way round: clips made from one source video --------------------
def _merge_moments(found: list[dict]) -> list[dict]:
    """Moments of the source that clips used, overlapping ones merged (up to 2 min
    each): who clipped each one and their views, most-viewed first."""
    spans = sorted(((p["start"], p["end"], c) for c in found for p in c["parts"]), key=lambda x: x[0])
    moments: list[dict] = []
    for s, e, c in spans:
        m = moments[-1] if moments else None
        # overlaps the previous moment, and together they're still clip-sized (2 min)
        if m and s < m["end"] - 3 and max(m["end"], e) - m["start"] <= 120:
            m["end"] = max(m["end"], e)
            if c["id"] not in m["clip_ids"]:
                m["clip_ids"].append(c["id"])
                m["views"] += c.get("views") or 0
        else:
            moments.append({"start": s, "end": e, "clip_ids": [c["id"]], "views": c.get("views") or 0})
    for m in moments:
        m["clips"] = len(m["clip_ids"])
    # what worked for others first: the views their clips got, then how many clipped it
    return sorted(moments, key=lambda m: (-m["views"], -m["clips"]))


def clips_from_source(video_id: str, clipper_urls: list[str] | None = None, log=print,
                      max_candidates: int | None = None) -> dict:
    """Other channels' clips made from `video_id`, with which part of it each used,
    and the moments of it that got clipped (most-clipped first)."""
    max_candidates = max_candidates or int(env("DISCOVER_SOURCE_CANDIDATES", "80"))
    log("reading the video's captions")
    src = details(video_id)
    if not src["words"]:
        raise RuntimeError("This video has no YouTube captions, so clips can't be matched to it.")
    streamer = src["channel"]
    # words from the title that say what the stream was (no "...", episode numbers kept)
    title_words = " ".join(w for w in re.split(r"[^\w#]+", src["title"]) if len(w) > 1)[:80]
    first = re.sub(r"\W+", "", streamer.split()[0].lower()) if streamer.split() else ""
    queries = [f"ytsearch40:{video_id}", f"ytsearch40:{streamer} {title_words}",
               f"ytsearch30:clip {streamer} {title_words}",
               f"https://www.youtube.com/hashtag/{re.sub(r'[^a-z0-9]', '', streamer.lower())}",
               f"https://www.youtube.com/hashtag/{first}clips"]
    cands: dict[str, dict] = {}
    for k, url in enumerate(queries, 1):
        log(f"looking for clips ({k}/{len(queries)} searches)")
        try:
            for e in _cached("search", url, 6 * 3600, lambda u=url: _flat(u, 60)):
                if e["id"] != video_id and (e.get("duration") or 0) <= 20 * 60:
                    cands.setdefault(e["id"], {"title": e.get("title") or "", "views": e.get("view_count")})
        except Exception:  # noqa: BLE001
            continue
    for url in clipper_urls or []:  # the clippers you follow
        try:
            for c in list_clips(url, 30):
                cands.setdefault(c["id"], {"title": c["title"], "views": c["views"]})
        except Exception:  # noqa: BLE001
            continue
    ids = list(cands)[:max_candidates]
    found = []
    for k, cid in enumerate(ids, 1):
        log(f"checking clip {k} of {len(ids)}")
        try:
            d = details(cid)
        except RuntimeError:
            continue
        if src.get("timestamp") and d.get("timestamp") and d["timestamp"] < src["timestamp"] - 3600:
            continue  # posted before the stream: can't be from it
        if d["channel_id"] and d["channel_id"] == src["channel_id"] and d["duration"] > 600:
            continue  # the streamer's own other long videos
        linked = any(l["id"] == video_id for l in d["links"])
        parts = [p for p in match(d, [src]) if p["source_id"] == video_id] if d["words"] else []
        if not parts and not linked:
            continue
        for p in parts:
            p.update(source_title=src["title"], source_channel=streamer, source_duration=src["duration"])
        found.append({"id": cid, "title": d["title"], "channel": d["channel"], "views": d.get("views"),
                      "duration": d["duration"], "upload_date": d["upload_date"], "linked": linked,
                      "kind": "short" if d["duration"] <= 180 else "video", "parts": parts,
                      "note": "" if parts else "Links this video, but its words didn't match (no captions, or music only)."})
    found.sort(key=lambda c: -(c.get("views") or 0))
    return {"source": {k: src[k] for k in ("id", "title", "channel", "duration", "upload_date")},
            "checked": len(ids), "clips": found, "moments": _merge_moments(found)}


# --- your settings: streamer channel and clipper channels per streamer ------
def _settings_path() -> Path:
    from .export import library_root
    return library_root() / "discover.json"


def load_settings() -> dict:
    from .cloud_store import configured, read_collection
    if configured():
        return read_collection("discover").get("settings", {"streamers": {}})
    try:
        return json.loads(_settings_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"streamers": {}}


def save_settings(data: dict) -> None:
    from .cloud_store import configured, replace_collection
    if configured():
        replace_collection("discover", {"settings": data})
        return
    path = _settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def streamer_channel(name: str) -> str:
    """The streamer's channel URL, from a video of theirs in your clips.csv."""
    from .export import library_root, read_sheet
    for row in read_sheet(library_root() / "clips.csv"):
        if (row.get("channel") or "") == name:
            m = LINK.search(row.get("source_url") or "")
            if m:
                try:
                    return details(m.group(1)).get("channel_url") or ""
                except RuntimeError:
                    continue
    return ""


# --- finding clippers and their clips ---------------------------------------
def find_clippers(streamer: str, streamer_channel_id: str = "", exclude: list[str] | None = None) -> list[dict]:
    """Channels posting clips of `streamer`: from hashtag pages and searches."""
    tag = re.sub(r"\W+", "", streamer.lower())
    first = re.sub(r"\W+", "", streamer.split()[0].lower()) if streamer.split() else tag
    q = urllib.parse.quote
    urls = [f"https://www.youtube.com/hashtag/{tag}", f"https://www.youtube.com/hashtag/{first}clips",
            f"https://www.youtube.com/hashtag/{first}", f"ytsearch80:{streamer}",
            f"ytsearch60:clip {streamer}", f"ytsearch60:momen {streamer}",
            f"https://www.youtube.com/results?search_query={q(streamer + ' clips')}&sp=EgIYAQ%253D%253D"]
    exclude = {x.lower() for x in exclude or []}
    seen: dict[str, dict] = {}
    for url in urls:
        try:
            ents = _cached("search", url, 6 * 3600, lambda u=url: _flat(u, 80))
        except Exception:  # noqa: BLE001
            continue
        for e in ents:
            cid, name = e.get("channel_id"), e.get("channel") or e.get("uploader") or ""
            if not cid or cid == streamer_channel_id or name.lower() in exclude \
                    or name.lower() == streamer.lower():
                continue
            c = seen.setdefault(cid, {"channel_id": cid, "name": name, "url": e.get("channel_url")
                                      or f"https://www.youtube.com/channel/{cid}", "found": 0,
                                      "views": 0, "examples": []})
            if all(x["id"] != e["id"] for x in c["examples"]):
                c["found"] += 1
                c["views"] += e.get("view_count") or 0
                if len(c["examples"]) < 3:
                    c["examples"].append({"id": e["id"], "title": e.get("title") or ""})
    return sorted(seen.values(), key=lambda c: (-c["found"], -c["views"]))


def search_clips(query: str, streamer_channel_id: str = "", limit: int = 80) -> list[dict]:
    """Clips matching `query` (e.g. "Windah GTA"): YouTube's best matches plus the
    newest uploads, without full streams (over 20 minutes) or the streamer's own
    long videos. The app sorts them by views."""
    q = query.strip()
    words = [_norm(w) for w in q.split() if _norm(w)]
    newest = f"https://www.youtube.com/results?search_query={urllib.parse.quote(q)}&sp=CAI%253D"
    seen: dict[str, dict] = {}
    for url in (f"ytsearch{limit}:{q}", newest, f"ytsearch{limit // 2}:{q} shorts",
                f"ytsearch{limit // 2}:clip {q}"):
        try:
            ents = _cached("search", url, 2 * 3600, lambda u=url: _flat(u, limit))
        except Exception:  # noqa: BLE001
            continue
        for k, e in enumerate(ents):
            dur = e.get("duration")
            if e["id"] in seen or (dur and dur > 20 * 60):
                continue
            # YouTube also returns loosely related videos: keep ones with every word you typed
            text = _norm(" ".join(str(e.get(x) or "") for x in ("title", "channel", "description")))
            if not all(w in text for w in words):
                continue
            mine = streamer_channel_id and e.get("channel_id") == streamer_channel_id
            seen[e["id"]] = {"id": e["id"], "title": e.get("title") or "", "views": e.get("view_count"),
                             "duration": dur, "kind": "short" if dur is None or dur <= 180 else "video",
                             "order": len(seen), "channel": e.get("channel") or e.get("uploader") or "",
                             "channel_url": e.get("channel_url") or "", "streamer_own": bool(mine),
                             "newest": url == newest}
    return list(seen.values())


def list_clips(channel_url: str, per_tab: int = 30) -> list[dict]:
    """A clipper's Shorts and videos, newest first per tab (cached 3 hours)."""
    base = _channel_url(channel_url)
    out = []
    for tab in ("shorts", "videos"):
        try:
            ents = _cached("tabs", f"{base}/{tab}", 3 * 3600, lambda t=tab: _flat(f"{base}/{t}", per_tab))
        except Exception:  # noqa: BLE001
            continue
        for k, e in enumerate(ents):
            out.append({"id": e["id"], "title": e.get("title") or "", "views": e.get("view_count"),
                        "duration": e.get("duration"), "kind": "short" if tab == "shorts" else "video",
                        "order": k, "channel_url": base})
    return out
