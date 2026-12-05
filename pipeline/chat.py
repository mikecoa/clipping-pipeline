"""Moments where a stream's live chat explodes (YouTube chat replay).

The chat replay is downloaded once (only the chat, no video) and boiled down to
how much chat there is every 10 seconds, with laughs (wkwk, haha, 🤣, ngakak…)
counting double and hype (GG, anjay, !!!, 😱…) one and a half. A spike is
chat well above the usual level around it. Chat reacts a few seconds after
what happened, so each moment starts about 40 s before the spike's peak and
ends shortly after it, then moves to the nearest sentence breaks.

Saved per video in work/_chat/<id>.json, so a second look is instant.
"""
from __future__ import annotations

import json
import re
import statistics
import tempfile
import threading
from collections import Counter
from pathlib import Path

from .common import WORK

BIN = 10.0           # seconds per chat count
SMOOTH = 3           # bins summed for a spike (30 s)
LEAD, TAIL = 40.0, 10.0
MIN_GAP = 90.0       # seconds between two spikes
VERSION = 3

LAUGH = re.compile(r"(wk){2,}|(kw){2,}|(ha){2,}|(he){3,}|(xi){2,}|ngakak|lol\b|lmao|kocak|😂|🤣|😹|🤭|😆|😭"
                   r"|:[^:\s]*(laugh|crying|joy|lol|lmao|rofl)[^:\s]*:", re.I)  # :...: = YouTube's own emotes
# common words that say nothing about the moment, left out of "what chat said"
FILLER = set("""di ke dan yang aja ini itu ya yg ga gak nggak udah sih kok dong deh kan si sama mau aku gw gue lu lo
kamu bang bg om kak min the a an is it to of and in you i me my lah pun juga ada jadi tapi buat
dari nya tuh nih apa""".split())
HYPE = re.compile(r"\bgg\b|anjay|anjir|anjr|gila|wow|omg|wtf|!!+|😱|🔥|😮|😳|💀|\?\?+|asli", re.I)


def message_text(action: dict) -> tuple[float, str] | None:
    """(seconds into the video, text) of one chat replay line, or None for
    anything that isn't a chat message (stickers, member joins…)."""
    replay = action.get("replayChatItemAction") or {}
    try:
        offset = float(replay.get("videoOffsetTimeMsec", "")) / 1000
    except ValueError:
        return None
    for act in replay.get("actions") or []:
        item = (act.get("addChatItemAction") or {}).get("item") or {}
        msg = item.get("liveChatTextMessageRenderer") or item.get("liveChatPaidMessageRenderer")
        if not msg:
            continue
        parts = []
        for run in (msg.get("message") or {}).get("runs") or []:
            if "text" in run:
                parts.append(run["text"])
            elif "emoji" in run:  # a plain emoji's id is the character; others keep their :name:
                emoji = run["emoji"]
                eid = emoji.get("emojiId", "")
                parts.append(eid if len(eid) <= 4 and not emoji.get("isCustomEmoji") else
                             (emoji.get("shortcuts") or [""])[0])
        return offset, " ".join(parts).strip()
    return None


def counts(lines, duration: float) -> tuple[list[float], list[int]]:
    """Weighted chat per BIN seconds, and the raw message count per bin."""
    n = int(duration // BIN) + 1
    weighted, raw = [0.0] * n, [0] * n
    for offset, text in lines:
        if offset < 0 or not text:
            continue
        i = min(n - 1, int(offset // BIN))
        weight = 2.0 if LAUGH.search(text) else 1.5 if HYPE.search(text) else 1.0
        weighted[i] += weight
        raw[i] += 1
    return weighted, raw


def spikes(weighted: list[float], raw: list[int], texts: dict[int, list[str]], n: int = 12) -> list[dict]:
    """The n biggest chat spikes, MIN_GAP apart, strongest first."""
    if not weighted:
        return []
    k = SMOOTH
    sums = [sum(weighted[max(0, i - k + 1): i + 1]) for i in range(len(weighted))]
    half = 30  # bins either side (5 minutes) for the usual chat level
    found = []
    for i, value in enumerate(sums):
        window = sums[max(0, i - half): i + half + 1]
        base = statistics.median(window) if window else 0
        lift = (value - base) / (base + 3)  # +3: a quiet chat going from 0 to 4 isn't a spike
        if value >= 6 and lift > 0.8:
            found.append((lift, i, value, base))
    picks: list[dict] = []
    for lift, i, value, base in sorted(found, reverse=True):
        # the 30 s window ends at bin i; its busiest bin is the reaction peak
        lo = max(0, i - k + 1)
        peak_bin = max(range(lo, i + 1), key=lambda j: weighted[j])
        peak = peak_bin * BIN + BIN / 2
        if any(abs(peak - p["peak"]) < MIN_GAP for p in picks):
            continue
        said = Counter(w for j in range(lo, i + 1) for t in texts.get(j, []) for w in _tokens(t))
        laughs = sum(1 for j in range(lo, i + 1) for t in texts.get(j, []) if LAUGH.search(t))
        msgs = sum(raw[lo: i + 1])
        picks.append({"peak": round(peak, 1), "start": max(0.0, round(peak - LEAD, 1)), "end": round(peak + TAIL, 1),
                      "lift": round(lift, 2), "per_min": round(msgs * 60 / (k * BIN)),
                      "kind": "laugh" if laughs >= msgs * 0.25 else "hype",
                      "said": [f"{w} ×{c}" for w, c in said.most_common(3)]})
        if len(picks) == n:
            break
    top = max((p["lift"] for p in picks), default=1)
    for p in picks:  # 0-1, relative to this stream's biggest spike
        p["score"] = round(min(1.0, p["lift"] / top), 2)
    return picks


def _tokens(text: str) -> list[str]:
    out = []
    for w in re.findall(r":[\w-]+:|[\w']+|[\U0001F300-\U0001FAFF]", text.lower()):
        w = re.sub(r"(wk|kw|ha|he|xi)\1+", lambda m: m.group(1) * 3, w)  # wkwkwkwk -> wkwkwk
        if w not in FILLER and (len(w) > 1 or not w.isalnum()):
            out.append(w)
    return out


def _cache(video_id: str) -> Path:
    return WORK / "_chat" / f"{video_id}.json"


def load(video_id: str) -> dict:
    try:
        data = json.loads(_cache(video_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if data.get("version") == VERSION else {}


def analyse(path: Path, duration: float) -> list[dict]:
    lines, texts = [], {}
    with path.open(encoding="utf-8") as f:
        for raw in f:
            try:
                got = message_text(json.loads(raw))
            except ValueError:
                continue
            if got:
                lines.append(got)
                texts.setdefault(int(got[0] // BIN), []).append(got[1])
    if not lines:
        raise RuntimeError("The chat replay has no messages.")
    weighted, raw = counts(lines, max(duration, lines[-1][0] + 1))
    return spikes(weighted, raw, texts)


class ChatFinder:
    """Downloads and reads one chat replay at a time in the background."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.jobs: dict[str, dict] = {}
        self.current = ""

    def start(self, url: str) -> str:
        from .fetch import probe
        info = probe(url)
        vid = info["id"]
        if not (info.get("subtitles") or {}).get("live_chat"):
            raise ValueError("This video has no chat replay (it wasn't a live stream, or chat was off).")
        with self.lock:
            if self.current and self.current != vid:
                raise ValueError("Another video's chat is being read. Wait for it to finish.")
            if self.current == vid:
                return vid
            self.current = vid
            self.jobs[vid] = {"state": "running", "mb": 0.0, "moments": [], "error": "", "messages": 0}
        threading.Thread(target=self._run, args=(url, info), daemon=True).start()
        return vid

    def _run(self, url: str, info: dict) -> None:
        import yt_dlp

        from .fetch import _section_opts
        vid = info["id"]
        job = self.jobs[vid]

        def hook(d: dict) -> None:
            job["mb"] = round((d.get("downloaded_bytes") or 0) / 1e6, 1)

        try:
            with tempfile.TemporaryDirectory() as tmp:
                opts = {**_section_opts(), "skip_download": True, "writesubtitles": True,
                        "subtitleslangs": ["live_chat"], "outtmpl": str(Path(tmp) / "chat"),
                        "quiet": True, "no_warnings": True, "progress_hooks": [hook]}
                opts.pop("format", None)
                with yt_dlp.YoutubeDL(opts) as ydl:
                    ydl.process_ie_result(info, download=True)
                files = list(Path(tmp).glob("*.live_chat.json"))
                if not files:
                    raise RuntimeError("YouTube didn't give the chat replay.")
                found = analyse(files[0], float(info.get("duration") or 0))
            snap(url, found)
            path = _cache(vid)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"version": VERSION, "moments": found}, ensure_ascii=False), encoding="utf-8")
            job.update(state="done", moments=found)
        except Exception as e:  # noqa: BLE001  YouTube refused, no chat, network
            job.update(state="failed", error=str(e)[:300])
        finally:
            with self.lock:
                self.current = ""

    def status(self, video_id: str) -> dict:
        if video_id in self.jobs:
            return dict(self.jobs[video_id])
        saved = load(video_id)
        if saved:
            return {"state": "saved", "mb": 0, "moments": saved["moments"], "error": ""}
        return {"state": "idle", "mb": 0, "moments": [], "error": ""}


def snap(url: str, found: list[dict]) -> None:
    """Move each moment's edges to sentence breaks (when there are captions)."""
    from .moments import breaks, check_edges, end_ok, snap_end, snap_start, start_ok
    try:
        from .titles import caption_words
        _, words = caption_words(url)
    except Exception:  # noqa: BLE001  no captions: keep the plain window
        return
    bs = breaks(words)
    for m in found:
        if bs and not start_ok(m["start"], bs) and (s := snap_start(m["start"], bs)) is not None:
            m["start"] = s
        if bs and not end_ok(m["end"], bs) and (e := snap_end(m["end"], bs)) is not None:
            m["end"] = e
        m.update({k: v for k, v in check_edges(words, m["start"], m["end"]).items() if k in ("start_ok", "end_ok")})


CHAT = ChatFinder()
