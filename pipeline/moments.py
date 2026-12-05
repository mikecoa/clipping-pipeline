"""Find clip-worthy moments from a video's YouTube captions, before anything is
downloaded, and keep clip edges on sentence breaks.

Scoring: the transcript is read in blocks of a few minutes by the local Ollama
model (OLLAMA_MODEL), which proposes up to three moments per block and rates
each one 0-1 on
  hook      do the first seconds grab attention,
  complete  is there a setup and a payoff, understandable on its own,
  packed    how much happens (laughs, shock, action) per second.
The score is 0.4 hook + 0.3 complete + 0.3 packed. It works on streams too fresh
to have YouTube's "Most replayed" data. Results are saved per video in
work/_moments/<id>.json after every block, so a stopped scan continues.

Sentence breaks: auto captions time each word. A pause of MOMENT_PAUSE seconds
(default 0.9) between two words, or a word ending in . ? !, is a break. A clip
edge inside a sentence is flagged, and can be moved to the nearest break.
"""
from __future__ import annotations

import json
import math
import re
import threading
import urllib.error
import urllib.request
from pathlib import Path

from .common import WORK, env

VERSION = 1
BLOCK = 480.0    # seconds of transcript the model reads at once
OVERLAP = 60.0   # blocks overlap, so a moment on a block edge is still seen whole
TOLERANCE = 0.3  # how far (s) an edge may sit inside a word and still count as a break

SYSTEM = (
    "You are an editor who cuts short vertical clips (TikTok, YouTube Shorts) from gaming "
    "livestreams. You get part of a stream's transcript (YouTube auto captions, which may contain "
    "mistakes), one caption line per row with its time in the stream. Pick the moments that work as "
    "a standalone clip of 20 to 90 seconds: something funny, surprising, scary or dramatic, a fail, a "
    "win, a strong reaction, or a short story with a payoff. Skip quiet talk, reading chat, menus and "
    "setup that never pays off.")

PROMPT = (
    "Reply as JSON: {\"moments\": [{\"start\": \"h:mm:ss\", \"end\": \"h:mm:ss\", \"title\": \"...\", "
    "\"hook\": 0.0, \"complete\": 0.0, \"packed\": 0.0, \"reason\": \"...\"}]}\n"
    "- start and end: times from the rows above; start where the moment's first sentence starts and "
    "end after its payoff.\n"
    "- hook (0 to 1): do the first 3 seconds make people stay?\n"
    "- complete (0 to 1): does it have a setup and a payoff, and make sense without the rest of the stream?\n"
    "- packed (0 to 1): how much happens per second (laughs, shock, action, emotion)?\n"
    "- title: 3 to 8 words in the streamer's own language and slang.\n"
    "- reason: up to 8 words in English, why it works (or what holds it back).\n"
    "At most 3 moments. Be strict: an empty list is fine when nothing here is worth clipping.")


def _hms(t: float) -> str:
    t = int(t)
    return f"{t // 3600}:{t % 3600 // 60:02d}:{t % 60:02d}"


def parse_clock(value) -> float | None:
    """'1:02:03', '62:03', 3723 or '3723.5' -> seconds (None if it isn't a time)."""
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value or "").strip().strip("[]")
    if not re.fullmatch(r"\d+(:\d{1,2}){0,2}(\.\d+)?", text):
        return None
    secs = 0.0
    for part in text.split(":"):
        secs = secs * 60 + float(part)
    return secs


# --- sentence breaks ----------------------------------------------------------------
def breaks(words: list[tuple[float, str]]) -> list[tuple[float, float]]:
    """(end of the last word before it, start of the next word) for every break,
    including the silence before the first word and after the last one."""
    if not words:
        return []
    pause = float(env("MOMENT_PAUSE", "0.9"))
    out = [(words[0][0] - 1.0, words[0][0])]
    for (t, word), (nt, _) in zip(words, words[1:]):
        gap = nt - t
        if gap >= pause or word.rstrip("\"'”)")[-1:] in ".?!…":
            out.append((t + min(gap, 0.6), nt))
    out.append((words[-1][0] + 0.6, math.inf))
    return out


def _near_words(words: list[tuple[float, str]], at: float, within: float = 1.5) -> bool:
    return any(abs(t - at) <= within for t, _ in words)


def start_ok(at: float, bs: list[tuple[float, float]]) -> bool:
    return any(end - TOLERANCE <= at <= start + TOLERANCE for end, start in bs)


def end_ok(at: float, bs: list[tuple[float, float]]) -> bool:
    return any(end - TOLERANCE <= at <= start + TOLERANCE for end, start in bs)


def snap_start(at: float, bs: list[tuple[float, float]]) -> float | None:
    """Where to start (0.1 s steps): the latest break before `at` within 10 s
    (keeps the setup), else the first one after it within 4 s."""
    before = [b for b in bs if at - 10 <= b[1] <= at + TOLERANCE]
    after = [b for b in bs if at < b[1] <= at + 4]
    pick = max(before, key=lambda b: b[1]) if before else min(after, key=lambda b: b[1]) if after else None
    if not pick:
        return None
    end, start = pick
    return round(max(0.0, end, start - 0.25), 1)


def snap_end(at: float, bs: list[tuple[float, float]]) -> float | None:
    """Where to end (0.1 s steps): the first break after `at` within 10 s
    (lets the payoff finish), else the last one before it within 4 s."""
    after = [b for b in bs if at - TOLERANCE <= b[0] <= at + 10 and b[0] != -math.inf]
    before = [b for b in bs if at - 4 <= b[0] < at - TOLERANCE]
    pick = min(after, key=lambda b: b[0]) if after else max(before, key=lambda b: b[0]) if before else None
    if not pick:
        return None
    end, start = pick
    return round(min(end + 0.2, start), 1)


def check_edges(words: list[tuple[float, str]], start: float, end: float) -> dict:
    """Whether a clip starts and ends on a sentence break, and where to move it."""
    bs = breaks(words)
    if not bs or not _near_words(words, start, 30) and not _near_words(words, end, 30):
        return {"known": False}
    s_ok = start_ok(start, bs) or not _near_words(words, start)
    e_ok = end_ok(end, bs) or not _near_words(words, end)
    out = {"known": True, "start_ok": s_ok, "end_ok": e_ok}
    if not s_ok:
        out["snap_start"] = snap_start(start, bs)
    if not e_ok:
        out["snap_end"] = snap_end(end, bs)
    return out


def edges(url: str, ranges: list[dict]) -> list[dict]:
    from .titles import caption_words
    _, words = caption_words(url)
    out = []
    for r in ranges:
        try:
            out.append(check_edges(words, float(r["start"]), float(r["end"])))
        except (KeyError, TypeError, ValueError):
            out.append({"known": False})
    return out


# --- scoring ------------------------------------------------------------------------
def score_of(m: dict) -> float:
    return round(0.4 * m["hook"] + 0.3 * m["complete"] + 0.3 * m["packed"], 2)


def _unit(value) -> float:
    try:
        return min(1.0, max(0.0, float(value)))
    except (TypeError, ValueError):
        return 0.0


def clean_moments(raw, block: tuple[float, float], words: list[tuple[float, str]],
                  lines: list[tuple[float, float, str]]) -> list[dict]:
    """The model's moments for one block, checked, snapped to sentence breaks and scored."""
    from .titles import _clean, range_text
    bs = breaks(words)
    out = []
    for m in raw if isinstance(raw, list) else []:
        if not isinstance(m, dict):
            continue
        s, e = parse_clock(m.get("start")), parse_clock(m.get("end"))
        if s is None or e is None or e <= s or not block[0] - 5 <= s <= block[1] + 5:
            continue
        e = min(e, s + 150)
        if bs and not start_ok(s, bs) and (snapped := snap_start(s, bs)) is not None:
            s = snapped
        if bs and not end_ok(e, bs) and (snapped := snap_end(e, bs)) is not None:
            e = snapped
        s, e = round(s, 1), round(e, 1)
        if e - s < 12:
            continue
        item = {"start": s, "end": e, "title": _clean(str(m.get("title") or "")),
                "hook": _unit(m.get("hook")), "complete": _unit(m.get("complete")),
                "packed": _unit(m.get("packed")), "reason": " ".join(str(m.get("reason") or "").split())[:80]}
        item["score"] = score_of(item)
        text = range_text(lines, s, e)
        item["quote"] = text[:180] + ("…" if len(text) > 180 else "")
        item.update({k: v for k, v in check_edges(words, s, e).items() if k in ("start_ok", "end_ok")})
        out.append(item)
    return out


def dedupe(moments: list[dict]) -> list[dict]:
    """Best first; a moment mostly inside a better one is dropped."""
    kept: list[dict] = []
    for m in sorted(moments, key=lambda m: -m["score"]):
        if all(min(m["end"], k["end"]) - max(m["start"], k["start"]) <
               0.5 * min(m["end"] - m["start"], k["end"] - k["start"]) for k in kept):
            kept.append(m)
    return kept


def blocks(duration: float) -> list[tuple[float, float]]:
    out, start = [], 0.0
    while start < max(duration, 1):
        out.append((start, min(duration, start + BLOCK) if duration else start + BLOCK))
        if not duration or out[-1][1] >= duration:
            break  # the end is read: no extra block inside the last one's overlap
        start += BLOCK - OVERLAP
    return out


def ask_model(transcript: str, video_title: str, channel: str) -> list:
    base = env("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
    model = env("OLLAMA_MODEL", "gemma4:12b")
    body = {"model": model, "stream": False, "think": False, "format": "json",
            "options": {"temperature": 0.2},
            "messages": [{"role": "system", "content": SYSTEM},
                         {"role": "user", "content": f"Stream: {video_title} (channel: {channel})\n\n"
                                                     f"{transcript}\n\n{PROMPT}"}]}

    def call(payload: dict) -> str:
        req = urllib.request.Request(f"{base}/api/chat", data=json.dumps(payload).encode("utf-8"),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=300) as r:
            return json.loads(r.read().decode("utf-8")).get("message", {}).get("content", "")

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
    reply = re.sub(r"<think>.*?</think>", "", reply, flags=re.S)
    try:
        data = json.loads(reply)
    except ValueError:
        match = re.search(r"\{.*\}", reply, flags=re.S)
        try:
            data = json.loads(match.group()) if match else {}
        except ValueError:
            data = {}
    return data.get("moments", []) if isinstance(data, dict) else []


def _cache(video_id: str) -> Path:
    return WORK / "_moments" / f"{video_id}.json"


def load_cache(video_id: str) -> dict:
    try:
        data = json.loads(_cache(video_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    model = env("OLLAMA_MODEL", "gemma4:12b")
    return data if data.get("version") == VERSION and data.get("model") == model else {}


def _save_cache(video_id: str, data: dict) -> None:
    path = _cache(video_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


class Scorer:
    """Scores one video at a time in the background; the page polls status()."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.jobs: dict[str, dict] = {}
        self.current = ""
        self.stop = False

    def start(self, url: str, refresh: bool = False) -> str:
        from .titles import caption_words
        info, words = caption_words(url)  # RuntimeError: no captions / YouTube refused
        vid = info["id"]
        with self.lock:
            if self.current and self.current != vid:
                raise ValueError("Another video is being scored. Stop it first.")
            if self.current == vid:
                return vid
            self.current, self.stop = vid, False
            self.jobs[vid] = {"state": "running", "done": 0, "total": 0, "moments": [], "error": ""}
        threading.Thread(target=self._run, args=(url, vid, refresh), daemon=True).start()
        return vid

    def cancel(self) -> None:
        self.stop = True

    def _run(self, url: str, vid: str, refresh: bool) -> None:
        from .titles import caption_words, captions
        job = self.jobs[vid]
        try:
            info, lines = captions(url)
            _, words = caption_words(url)
            duration = float(info.get("duration") or (lines[-1][1] if lines else 0))
            cache = {} if refresh else load_cache(vid)
            done = dict(cache.get("blocks") or {})
            todo = blocks(duration)
            job["total"] = len(todo)
            meta = (info.get("title") or "", info.get("channel") or info.get("uploader") or "")
            for block in todo:
                key = f"{block[0]:.0f}"
                if key not in done:
                    if self.stop:
                        job["state"] = "stopped"
                        break
                    rows = [f"[{_hms(s)}] {t}" for s, e, t in lines if e > block[0] and s < block[1]]
                    if rows:
                        raw = ask_model("\n".join(rows)[:12000], *meta)
                        done[key] = clean_moments(raw, block, words, lines)
                    else:
                        done[key] = []
                    _save_cache(vid, {"version": VERSION, "model": env("OLLAMA_MODEL", "gemma4:12b"),
                                      "blocks": done})
                job["done"] += 1
                job["moments"] = dedupe([m for ms in done.values() for m in ms])
            else:
                job["state"] = "done"
        except Exception as e:  # noqa: BLE001  Ollama down, YouTube refused
            job.update(state="failed", error=str(e)[:300])
        finally:
            with self.lock:
                self.current = ""

    def status(self, video_id: str) -> dict:
        job = self.jobs.get(video_id)
        if job:
            return {**job, "moments": list(job["moments"])}
        cache = load_cache(video_id)
        if cache.get("blocks"):  # scanned before: show those results without asking again
            found = dedupe([m for ms in cache["blocks"].values() for m in ms])
            return {"state": "saved", "done": 0, "total": 0, "moments": found, "error": ""}
        return {"state": "idle", "done": 0, "total": 0, "moments": [], "error": ""}


SCORER = Scorer()
