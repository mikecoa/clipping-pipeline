"""Title suggestions for Pick times ranges, written by a local Ollama model.

What is said in a range comes from YouTube's own captions (fetched once per
video, no download), so titles can be suggested before anything is clipped.
Ollama runs on this computer: free, nothing leaves the machine except the
captions request to YouTube.

Settings: OLLAMA_URL (default http://127.0.0.1:11434), OLLAMA_MODEL.
"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.request

from .common import env

_captions_cache: dict[str, tuple[dict, list[tuple[float, float, str]]]] = {}

SYSTEM = (
    "You write titles for short vertical clips (TikTok, YouTube Shorts, Reels) cut from a "
    "gaming livestream. The title is shown over the first seconds of the clip. Write one "
    "title: 3 to 8 words, catchy, true to what actually happens in the transcript, in the "
    "same language and slang the streamer uses (often Indonesian mixed with English). "
    "No quotes, hashtags, emojis or explanations: reply with the title only."
)


def _pick_track(info: dict) -> list[dict] | None:
    """Caption formats in the stream's own language: the original-language auto
    captions ('<lang>-orig'), else uploaded subtitles, else auto captions."""
    lang = env("TRANSCRIBE_LANG", "") or "en"
    auto, subs = info.get("automatic_captions") or {}, info.get("subtitles") or {}
    for key in (f"{lang}-orig", *[k for k in auto if k.endswith("-orig")]):
        if key in auto:
            return auto[key]
    return subs.get(lang) or auto.get(lang) or subs.get("en") or auto.get("en")


def captions(url: str) -> tuple[dict, list[tuple[float, float, str]]]:
    """(video info, [(start, end, text), ...]) from YouTube's captions, cached per video."""
    import yt_dlp

    from .fetch import _section_opts, probe

    if url in _captions_cache:  # same link again: no YouTube request at all
        return _captions_cache[url]

    info = probe(url)  # RuntimeError with YouTube's reason in plain words
    with yt_dlp.YoutubeDL({**_section_opts(), "quiet": True, "no_warnings": True}) as ydl:
        vid = info["id"]
        if vid in _captions_cache:
            return _captions_cache[vid]
        track = _pick_track(info)
        fmt = next((f for f in track or [] if f.get("ext") == "json3"), None)
        if not fmt:
            raise RuntimeError("This video has no YouTube captions to read the words from.")
        data = json.loads(ydl.urlopen(fmt["url"]).read().decode("utf-8"))
    lines, words = [], []
    for ev in data.get("events", []):
        text = "".join(s.get("utf8", "") for s in ev.get("segs") or []).strip()
        if text:
            start = ev.get("tStartMs", 0) / 1000
            lines.append((start, start + ev.get("dDurationMs", 0) / 1000, text))
        words.extend(json3_words(ev))
    _captions_cache[vid] = _captions_cache[url] = (info, lines)
    _words_cache[vid] = sorted(words)
    return info, lines


# video id -> [(start seconds, word)], each word timed by YouTube's auto captions
_words_cache: dict[str, list[tuple[float, str]]] = {}


def json3_words(event: dict) -> list[tuple[float, str]]:
    """One caption event's words with their start times. Auto captions time each
    word (tOffsetMs); uploaded subtitles only time the line, so its words share it."""
    start = event.get("tStartMs", 0)
    out = []
    for seg in event.get("segs") or []:
        text = (seg.get("utf8") or "").strip()
        if text and text != "\n":
            out.append(((start + seg.get("tOffsetMs", 0)) / 1000, text))
    return out


def caption_words(url: str) -> tuple[dict, list[tuple[float, str]]]:
    """(video info, [(start, word), ...]) from the same cached captions request."""
    info, _ = captions(url)
    return info, _words_cache.get(info["id"], [])


def range_text(lines: list[tuple[float, float, str]], start: float, end: float) -> str:
    text = " ".join(t for s, e, t in lines if e > start and s < end)
    return re.sub(r"\s+", " ", text).strip()


def _clean(title: str) -> str:
    title = re.sub(r"<think>.*?</think>", "", title, flags=re.S).strip()
    title = next((ln for ln in title.splitlines() if ln.strip()), "")
    title = re.sub(r"^(title|judul)\s*:\s*", "", title.strip(), flags=re.I)
    title = title.strip(" \"'“”‘’*#`").rstrip(".")
    return title[:80].strip()


def ollama_title(text: str, video_title: str, channel: str, keep_alive: int | str | None = None) -> str:
    """keep_alive: how long Ollama keeps the model loaded afterwards (0 = unload now,
    used inside the pipeline so the GPU memory is free for Whisper; None = Ollama's default)."""
    base = env("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
    model = env("OLLAMA_MODEL", "gemma4:12b")
    body = {
        "model": model,
        "stream": False,
        "think": False,  # a title needs no reasoning: ~10x faster on thinking models
        **({} if keep_alive is None else {"keep_alive": keep_alive}),
        "options": {"temperature": 0.7},
        "messages": [
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": f"Stream: {video_title} (channel: {channel})\n"
                                        f"What is said in the clip (auto captions, may contain "
                                        f"mistakes):\n{text}"},
        ],
    }
    def call(payload: dict) -> dict:
        req = urllib.request.Request(f"{base}/api/chat", data=json.dumps(payload).encode("utf-8"),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=180) as r:
            return json.loads(r.read().decode("utf-8"))

    try:
        try:
            reply = call(body)
        except urllib.error.HTTPError as e:
            if e.code != 400 or "think" not in e.read().decode("utf-8", "replace"):
                raise
            body.pop("think")  # a model without the thinking setting
            reply = call(body)
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")
        if e.code == 404 or "not found" in detail:
            raise RuntimeError(f"The Ollama model {model} isn't downloaded. Run: ollama pull {model}")
        raise RuntimeError(f"Ollama error {e.code}: {detail[:200]}")
    except urllib.error.URLError:
        raise RuntimeError("Ollama isn't running. Start the Ollama app, then try again.")
    return _clean(reply.get("message", {}).get("content", ""))


OPTIONS_PROMPT = (
    "Write 3 different titles for this clip, each 3 to 8 words, in the streamer's language and slang:\n"
    "1. a curiosity hook that makes people need to see what happens (don't give the ending away)\n"
    "2. funny or dramatic, the strongest emotion of the moment\n"
    "3. straightforward: what happens, clearly\n"
    "True to the transcript. No hashtags, no quotes. Up to one emoji per title is fine.\n"
    'Reply as JSON: {"titles": ["...", "...", "..."]}')


def ollama_titles(text: str, video_title: str, channel: str) -> list[str]:
    """Three title options in different styles (see OPTIONS_PROMPT)."""
    base = env("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
    model = env("OLLAMA_MODEL", "gemma4:12b")
    body = {"model": model, "stream": False, "think": False, "format": "json",
            "options": {"temperature": 0.8},
            "messages": [{"role": "system", "content": SYSTEM.replace("Write one title", "Write titles")
                          .replace("reply with the title only", "follow the reply format")},
                         {"role": "user", "content": f"Stream: {video_title} (channel: {channel})\n"
                                                     f"What is said in the clip (auto captions, may contain "
                                                     f"mistakes):\n{text}\n\n{OPTIONS_PROMPT}"}]}
    req = urllib.request.Request(f"{base}/api/chat", data=json.dumps(body).encode("utf-8"),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=180) as r:
            reply = json.loads(r.read().decode("utf-8")).get("message", {}).get("content", "")
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")
        if e.code == 404 or "not found" in detail:
            raise RuntimeError(f"The Ollama model {model} isn't downloaded. Run: ollama pull {model}")
        raise RuntimeError(f"Ollama error {e.code}: {detail[:200]}")
    except urllib.error.URLError:
        raise RuntimeError("Ollama isn't running. Start the Ollama app, then try again.")
    try:
        got = json.loads(reply).get("titles") or []
    except (ValueError, AttributeError):
        got = []
    out = []
    for t in got if isinstance(got, list) else []:
        t = _clean(str(t))
        if t and t.lower() not in (x.lower() for x in out):
            out.append(t)
    return out[:3]


def suggest_titles(url: str, ranges: list[dict]) -> list[dict]:
    """One {"title": ..., "options": [...]} or {"error": ...} per range ({start, end, peak?} in seconds).
    For an AI-trimmed range only the words around the peak are used, since the
    finished clip is the part nearest the peak."""
    info, lines = captions(url)
    out = []
    for r in ranges:
        start, end = float(r["start"]), float(r["end"])
        if r.get("peak") is not None and end - start > 90:
            start, end = max(start, float(r["peak"]) - 40), min(end, float(r["peak"]) + 40)
        text = range_text(lines, start, end)
        if not text:
            out.append({"error": "No words in YouTube's captions for this range."})
            continue
        try:
            meta = (info.get("title") or "", info.get("channel") or info.get("uploader") or "")
            options = ollama_titles(text[:4000], *meta)
            if not options:  # a model that ignores the JSON format: one plain title
                options = [t for t in [ollama_title(text[:4000], *meta)] if t]
            out.append({"title": options[0], "options": options} if options
                       else {"error": "Ollama returned no title."})
        except RuntimeError as e:
            out.append({"error": str(e)})
            if "isn't running" in str(e) or "isn't downloaded" in str(e):
                out += [{"error": str(e)}] * (len(ranges) - len(out))  # same for the rest
                break
    return out
