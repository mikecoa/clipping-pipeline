"""Moments viewers pointed at in the comments ("7:10 nih buat klip 😂").

The video's top comments are read once (no video download) and every time
written in them (7:10, 1:02:33) becomes a vote for that moment, weighted by
the comment's likes. Votes within CLUSTER seconds of each other are one
moment. People tag the time where the funny bit starts, so a moment starts a
few seconds before the tagged time and runs about 40 s, then moves to the
nearest sentence breaks.

Saved per video in work/_comments/<id>.json; "Read again" fetches newer ones.
"""
from __future__ import annotations

import json
import math
import re
import threading
from pathlib import Path

from .common import WORK

MAX_COMMENTS = 600   # top comments read (about 10-15 s)
CLUSTER = 30.0       # seconds: tags this close are the same moment
LEAD, TAIL = 6.0, 38.0
VERSION = 1

STAMP = re.compile(r"(?<![\d:])(?:(\d{1,2}):)?(\d{1,3}):([0-5]\d)(?![\d:])")


def stamps(text: str, duration: float = 0) -> list[tuple[float, str]]:
    """(seconds, what the comment says about it) for each time in a comment.
    A list of times ("1:00 intro 2:30 fail") keeps each time's own words."""
    found = []
    matches = list(STAMP.finditer(text))
    for n, m in enumerate(matches):
        h, mi, s = int(m.group(1) or 0), int(m.group(2)), int(m.group(3))
        if m.group(1) and mi > 59:
            continue
        t = h * 3600 + mi * 60 + s
        if duration and t > duration:
            continue
        end = matches[n + 1].start() if n + 1 < len(matches) else len(text)
        words = re.sub(r"\s+", " ", text[m.end():end]).strip(" -–—:|,.")
        if not words and n == len(matches) - 1:  # "lucu banget 7:10": words before the time
            words = re.sub(r"\s+", " ", text[:m.start()]).strip(" -–—:|,.")
        found.append((float(t), words))
    return found


def moments(comments: list[dict], duration: float = 0, n: int = 15) -> list[dict]:
    """The n moments viewers tagged most, strongest first."""
    votes = []  # (time, weight, likes, words)
    for c in comments:
        if c.get("author_is_uploader") and len(stamps(c.get("text", ""))) > 3:
            continue  # the streamer's own chapter list says where, not what was funny
        tagged = stamps(c.get("text") or "", duration)
        if not tagged:
            continue
        likes = int(c.get("like_count") or 0)
        share = (1 + likes) / len(tagged)  # a long list of times counts once in total
        votes += [(t, share, likes, words) for t, words in tagged]
    votes.sort()
    groups: list[list[tuple]] = []
    for v in votes:
        if groups and v[0] - groups[-1][0][0] <= CLUSTER:
            groups[-1].append(v)
        else:
            groups.append([v])
    picks = []
    for g in groups:
        weight = sum(v[1] for v in g)
        top = max(g, key=lambda v: (v[2], len(v[3])))
        anchor = min(v[0] for v in g if v[1] >= top[1] * 0.5)  # earliest well-liked tag
        quote = next((v[3] for v in sorted(g, key=lambda v: -v[2]) if v[3]), "")
        picks.append({"tag": anchor, "start": max(0.0, anchor - LEAD), "end": anchor + TAIL,
                      "comments": len(g), "likes": sum(v[2] for v in g),
                      "quote": quote[:160], "weight": weight})
    picks.sort(key=lambda p: -p["weight"])
    picks = picks[:n]
    top = max((p["weight"] for p in picks), default=1)
    for p in picks:  # 0-1 on a log scale: 300 likes vs 30 isn't 10x funnier
        p["score"] = round(math.log1p(p.pop("weight")) / math.log1p(top), 2) if top > 0 else 0
    return picks


def _cache(video_id: str) -> Path:
    return WORK / "_comments" / f"{video_id}.json"


def load(video_id: str) -> dict:
    try:
        data = json.loads(_cache(video_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if data.get("version") == VERSION else {}


class CommentFinder:
    """Reads one video's comments at a time in the background."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.jobs: dict[str, dict] = {}
        self.current = ""

    def start(self, url: str) -> str:
        from .fetch import probe
        info = probe(url)
        vid = info["id"]
        with self.lock:
            if self.current and self.current != vid:
                raise ValueError("Another video's comments are being read. Wait for it to finish.")
            if self.current == vid:
                return vid
            self.current = vid
            self.jobs[vid] = {"state": "running", "moments": [], "error": "", "read": 0, "tagged": 0}
        threading.Thread(target=self._run, args=(url, info), daemon=True).start()
        return vid

    def _run(self, url: str, info: dict) -> None:
        import yt_dlp

        from .chat import snap
        from .fetch import _section_opts
        vid = info["id"]
        job = self.jobs[vid]
        try:
            opts = {**_section_opts(), "skip_download": True, "getcomments": True, "quiet": True,
                    "no_warnings": True, "extractor_args": {"youtube": {
                        "max_comments": [str(MAX_COMMENTS), "all", "0", "0"], "comment_sort": ["top"]}}}
            opts.pop("format", None)
            with yt_dlp.YoutubeDL(opts) as ydl:
                full = ydl.extract_info(url, download=False)
            comments = full.get("comments") or []
            if not comments:
                raise RuntimeError("This video has no comments (or they're turned off).")
            duration = float(full.get("duration") or info.get("duration") or 0)
            found = moments(comments, duration)
            snap(url, found)
            tagged = sum(1 for c in comments if stamps(c.get("text") or "", duration))
            path = _cache(vid)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"version": VERSION, "moments": found, "read": len(comments),
                                        "tagged": tagged}, ensure_ascii=False), encoding="utf-8")
            job.update(state="done", moments=found, read=len(comments), tagged=tagged)
        except Exception as e:  # noqa: BLE001  YouTube refused, comments off, network
            job.update(state="failed", error=str(e)[:300])
        finally:
            with self.lock:
                self.current = ""

    def status(self, video_id: str) -> dict:
        if video_id in self.jobs:
            return dict(self.jobs[video_id])
        saved = load(video_id)
        if saved:
            return {"state": "saved", "moments": saved["moments"], "error": "",
                    "read": saved.get("read", 0), "tagged": saved.get("tagged", 0)}
        return {"state": "idle", "moments": [], "error": "", "read": 0, "tagged": 0}


COMMENTS = CommentFinder()
