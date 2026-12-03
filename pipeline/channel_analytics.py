"""Associate manually uploaded videos with clips and refresh public YouTube stats."""
from __future__ import annotations

import argparse
import json
import re
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse, parse_qs

import requests

from .cloud_store import configured, read_collection, replace_collection
from .common import env, load_env
from .export import library_root, read_sheet, write_sheet


def _path() -> Path:
    return library_root() / "analytics_links.json"


def load_links() -> dict[str, dict]:
    if configured():
        return read_collection("links")
    try:
        return json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_links(links: dict[str, dict]) -> None:
    if configured():
        replace_collection("links", links)
        return
    path = _path();path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(links, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def video_id(url: str, platform: str) -> str:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower().removeprefix("www.")
    if parsed.scheme != "https":
        raise ValueError("Use an HTTPS video URL.")
    if platform == "youtube":
        if host == "youtu.be":
            candidate = parsed.path.strip("/")
        elif host in ("youtube.com", "m.youtube.com"):
            candidate = (parse_qs(parsed.query).get("v") or [""])[0] if parsed.path == "/watch" else parsed.path.removeprefix("/shorts/").strip("/") if parsed.path.startswith("/shorts/") else ""
        else:
            candidate = ""
        if re.fullmatch(r"[A-Za-z0-9_-]{11}", candidate):
            return candidate
    elif platform == "tiktok" and host in ("tiktok.com", "m.tiktok.com"):
        match = re.search(r"/video/(\d+)", parsed.path)
        if match:
            return match.group(1)
    raise ValueError(f"Enter a full {platform} video URL.")


def link(clip_id: str, platform: str, url: str, posted_at: str = "") -> dict:
    if platform not in ("youtube", "tiktok"):
        raise ValueError("Platform must be youtube or tiktok.")
    path = library_root() / "clips.csv"
    rows = read_sheet(path)
    row = next((r for r in rows if r.get("clip_id") == clip_id), None)
    if row is None:
        raise ValueError("Choose an existing finished clip ID.")
    if posted_at:
        when = datetime.fromisoformat(posted_at.replace("Z", "+00:00"))
        if when.tzinfo is None:
            raise ValueError("Posting time needs a time zone.")
    vid = video_id(url, platform)
    links = load_links();record = {"clip_id": clip_id, "platform": platform, "url": url, "video_id": vid,
                                  "posted_at": posted_at or row.get("posted_at", "")}
    links[f"{clip_id}:{platform}"] = record
    _save_links(links)
    if posted_at:
        row["posted_at"] = posted_at
        write_sheet(path, rows)
    return record


def refresh_youtube() -> dict:
    """YouTube Data API public statistics; owner OAuth is not needed for public videos."""
    key = env("YOUTUBE_API_KEY")
    if not key:
        raise ValueError("Set YOUTUBE_API_KEY in .env to update YouTube statistics.")
    links = [r for r in load_links().values() if r.get("platform") == "youtube"]
    if not links:
        return {"asked": 0, "updated": 0, "note": "Link a published YouTube video first."}
    from .stats import load, _save
    from time import time
    data = load();updated = 0
    for start in range(0, len(links), 50):
        batch = links[start:start+50]
        try:
            response = requests.get("https://www.googleapis.com/youtube/v3/videos",
                                    params={"part": "statistics", "id": ",".join(r["video_id"] for r in batch), "key": key}, timeout=30)
            response.raise_for_status()
            videos = {v["id"]: v for v in response.json().get("items", [])}
        except (requests.RequestException, ValueError):
            raise RuntimeError("YouTube statistics request failed. Check the API key and quota.") from None
        for row in batch:
            video = videos.get(row["video_id"])
            if not video:
                continue
            counts = video.get("statistics", {})
            data.setdefault(row["clip_id"], {})["youtube:" + row["video_id"]] = {
                "platform": "youtube", "url": row["url"], "views": int(counts.get("viewCount", 0)),
                "likes": int(counts.get("likeCount", 0)), "comments": int(counts.get("commentCount", 0)),
                "shares": 0, "fetched": time()}
            updated += 1
    _save(data)
    return {"asked": len(links), "updated": updated, "note": "TikTok statistics need an approved TikTok API connection."}


def main() -> None:
    load_env();parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    add = sub.add_parser("link");add.add_argument("clip_id");add.add_argument("platform", choices=("youtube", "tiktok"));add.add_argument("url");add.add_argument("--posted-at", default="")
    sub.add_parser("refresh")
    args = parser.parse_args()
    print(json.dumps(link(args.clip_id, args.platform, args.url, args.posted_at) if args.command == "link" else refresh_youtube()))


if __name__ == "__main__":
    main()
