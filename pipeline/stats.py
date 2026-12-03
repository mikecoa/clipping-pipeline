"""How your posted clips are doing, and the best times to post.

Views, likes, comments and shares of every clip that's live on a platform come
from Postiz (which asks YouTube/TikTok). They're kept in stats.json in your
Clipping folder: {clip_id: {post_id: {platform, url, views, likes, comments,
shares, fetched}}}. Each post is asked again at most every STATS_EVERY_HOURS
(default 3), and one update asks about at most STATS_MAX_CALLS posts (default
25), so the Postiz rate limit is never hit.

Best times: once enough clips have stats (BEST_TIMES_MIN_CLIPS, default 8), the
hours of the day whose clips got the most views on average; until then
BEST_HOURS (default 12,17,19,21), in this computer's time zone.
"""
from __future__ import annotations

import json
import time
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path

from .common import env
from .export import library_root, read_sheet

LIVE = {"posted", "scheduled", "drafted", "error"}


def _path() -> Path:
    return library_root() / "stats.json"


def load() -> dict:
    from .cloud_store import configured, read_collection
    if configured():
        return read_collection("stats")
    try:
        return json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save(data: dict) -> None:
    from .cloud_store import configured, replace_collection
    if configured():
        replace_collection("stats", data)
        return
    tmp = _path().with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(_path())


def _when(row: dict) -> datetime | None:
    try:
        return datetime.fromisoformat((row.get("posted_at") or "").replace("Z", "+00:00"))
    except ValueError:
        return None


def refresh() -> dict:
    """Ask Postiz for the numbers of posts that are live. Returns {asked, updated, note}."""
    from .publish import Postiz
    rows = [r for r in read_sheet(library_root() / "clips.csv")
            if r.get("postiz_post_ids") and r.get("status") in LIVE and _when(r)]
    if not rows:
        return {"asked": 0, "updated": 0, "note": "Nothing posted yet."}
    client = Postiz()
    dates = [_when(r) for r in rows]
    posts = {str(p.get("id")): p for p in client.list_posts((min(dates) - timedelta(days=2)).isoformat(),
                                                            (max(dates) + timedelta(days=2)).isoformat())}
    data = load()
    every = float(env("STATS_EVERY_HOURS", "3")) * 3600
    budget = int(env("STATS_MAX_CALLS", "25"))
    asked = updated = 0
    # the posts asked about longest ago go first
    todo = []
    for r in rows:
        for pid in r["postiz_post_ids"].split(";"):
            p = posts.get(pid)
            if not p or str(p.get("state") or "").upper() != "PUBLISHED":
                continue  # a draft, queued, failed or deleted: no numbers yet
            old = data.get(r["clip_id"], {}).get(pid, {})
            if time.time() - old.get("fetched", 0) >= every:
                todo.append((old.get("fetched", 0), r["clip_id"], pid, p))
    for _, cid, pid, p in sorted(todo)[:budget]:
        asked += 1
        try:
            nums = client.post_stats(pid)
        except SystemExit as e:  # rate limit or Postiz error: keep what we have
            return {"asked": asked, "updated": updated, "note": str(e)[:200]}
        entry = data.setdefault(cid, {}).setdefault(pid, {})
        entry.update(platform=(p.get("integration") or {}).get("providerIdentifier") or "",
                     url=p.get("releaseURL") or "", fetched=time.time())
        if nums:
            entry.update(nums)
            updated += 1
    _save(data)
    left = max(0, len(todo) - budget)
    return {"asked": asked, "updated": updated,
            "note": f"{left} more to update next time." if left else ""}


def summary() -> dict:
    """Per-clip totals, the top clips, and average views by hour posted (local time)."""
    data = load()
    rows = {r["clip_id"]: r for r in read_sheet(library_root() / "clips.csv")}
    clips = {}
    for cid, posts in data.items():
        tot = {"views": 0, "likes": 0, "comments": 0, "shares": 0}
        plats = {}
        for p in posts.values():
            for k in tot:
                tot[k] += int(p.get(k) or 0)
            if p.get("platform"):
                plats[p["platform"]] = {k: p.get(k) for k in ("views", "likes", "comments", "shares", "url")}
        row = rows.get(cid, {})
        when = _when(row)
        clips[cid] = {**tot, "platforms": plats, "caption": row.get("caption") or cid,
                      "posted_at": row.get("posted_at") or "",
                      "hour": when.astimezone().hour if when else None,
                      "fetched": max((p.get("fetched", 0) for p in posts.values()), default=0)}
    with_views = [c for c in clips.values() if c["views"]]
    by_hour = defaultdict(list)
    for c in with_views:
        if c["hour"] is not None:
            by_hour[c["hour"]].append(c["views"])
    hours = [{"hour": h, "clips": len(v), "avg_views": round(sum(v) / len(v))} for h, v in sorted(by_hour.items())]
    top = sorted(((cid, c) for cid, c in clips.items() if c["views"]), key=lambda x: -x[1]["views"])[:5]
    last = max((c["fetched"] for c in clips.values()), default=0)
    return {"clips": clips, "hours": hours,
            "top": [{"clip_id": cid, **{k: c[k] for k in ("caption", "views", "likes", "comments", "shares",
                                                         "platforms", "posted_at")}} for cid, c in top],
            "total_views": sum(c["views"] for c in clips.values()),
            "counted": len(with_views), "updated_at": last}


def best_hours(s: dict | None = None) -> tuple[list[int], str]:
    """(hours of the day, "stats" | "default")."""
    s = s or summary()
    need = int(env("BEST_TIMES_MIN_CLIPS", "8"))
    good = [h for h in s["hours"] if h["clips"] >= 2]
    if s["counted"] >= need and len(good) >= 2:
        # up to 4 hours, leaving out ones that get under half the views of the best hour
        best = max(h["avg_views"] for h in good)
        top = [h for h in sorted(good, key=lambda h: -h["avg_views"])[:4] if h["avg_views"] >= best / 2]
        return sorted(h["hour"] for h in top), "stats"
    hours = [int(h) for h in env("BEST_HOURS", "12,17,19,21").split(",") if h.strip().isdigit()]
    return sorted(set(h for h in hours if 0 <= h <= 23)) or [19], "default"


def next_slots(n: int, hours: list[int], taken: list[datetime] | None = None) -> list[datetime]:
    """The next n posting times at `hours` (local), from 30 min from now, skipping
    times within 2 hours of a post already scheduled."""
    taken = [t.astimezone() for t in taken or []]
    now = datetime.now().astimezone()
    out: list[datetime] = []
    day = now.replace(minute=0, second=0, microsecond=0)
    for d in range(60):
        for h in hours:
            t = (day + timedelta(days=d)).replace(hour=h)
            if t < now + timedelta(minutes=30):
                continue
            if any(abs((t - x).total_seconds()) < 7200 for x in taken + out):
                continue
            out.append(t)
            if len(out) >= n:
                return out
    return out


def scheduled_times() -> list[datetime]:
    """When your clips already scheduled in Postiz go out (from clips.csv)."""
    now = datetime.now().astimezone()
    return [w for r in read_sheet(library_root() / "clips.csv")
            if r.get("status") == "scheduled" and (w := _when(r)) and w > now]
