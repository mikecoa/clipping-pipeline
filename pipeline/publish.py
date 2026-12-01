"""Stage 3 — Postiz: upload each vertical clip and create one post per channel
(YouTube Shorts, TikTok, Instagram Reels) in a single API call.

Usage:
    python -m pipeline.publish work/<video_id> [--mode draft|schedule|now]
                               [--start 2026-12-01T15:00:00Z] [--every-hours 6]
    python -m pipeline.publish --list-integrations
    python -m pipeline.publish --sheet [--account MyAccount] --mode draft
        (multi-account: publishes rows of ~/Desktop/Clipping/clips.csv to the
         Postiz channels listed for each row's account in accounts.json)

Default mode is "draft": posts land in the Postiz calendar for you to review
and approve. Works with Postiz Cloud or a self-hosted instance (POSTIZ_URL).

Postiz API facts this relies on (docs.postiz.com/public-api):
  * Authorization header = the raw API key (no "Bearer").
  * POST /upload, multipart field "file" -> {id, path, ...}
  * POST /posts with posts[] = {integration:{id}, value:[{content, image:[{id,path}]}], settings:{__type,...}}
  * Rate limit ~30-90 requests/hour, so all channels for a clip go in ONE /posts call.
"""
from __future__ import annotations

import argparse
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

from .common import env, load_env, read_manifest, write_manifest
from .describe import post_text

SUPPORTED = {"youtube", "tiktok", "instagram", "instagram-standalone"}


class Postiz:
    def __init__(self) -> None:
        self.base = env("POSTIZ_URL", "https://api.postiz.com/public/v1").rstrip("/")
        self.s = requests.Session()
        self.s.headers["Authorization"] = env("POSTIZ_API_KEY", required=True)

    def _check(self, r: requests.Response) -> dict | list:
        if r.status_code == 429:
            raise SystemExit("Postiz rate limit hit (429). Wait an hour or raise API_LIMIT on self-hosted.")
        if not r.ok:
            raise SystemExit(f"Postiz {r.request.method} {r.url} -> {r.status_code}: {r.text[:500]}")
        return r.json()

    def integrations(self) -> list[dict]:
        return self._check(self.s.get(f"{self.base}/integrations", timeout=30))

    def upload(self, path: Path) -> dict:
        with path.open("rb") as f:
            r = self.s.post(f"{self.base}/upload",
                            files={"file": (path.name, f, "video/mp4")}, timeout=600)
        return self._check(r)

    def create_posts(self, body: dict) -> list:
        return self._check(self.s.post(f"{self.base}/posts", json=body, timeout=60))

    def post_stats(self, post_id: str) -> dict:
        """Views, likes, comments, shares of a live post (from the platform via Postiz).
        Empty when the platform gives none (e.g. not published yet)."""
        d = self._check(self.s.get(f"{self.base}/analytics/post/{post_id}", params={"date": 7}, timeout=60))
        if not isinstance(d, list):
            return {}
        out = {}
        for m in d:
            label = str(m.get("label") or "").lower()
            data = m.get("data") or []
            try:
                total = int(float(data[-1].get("total") or 0)) if data else 0
            except (TypeError, ValueError):
                continue
            for key in ("views", "likes", "comments", "shares"):
                if label.startswith(key[:-1]):
                    out[key] = total
        return out

    def list_posts(self, start: str, end: str) -> list[dict]:
        """Posts dated between start and end (ISO). Drafts included; posts you
        deleted in Postiz are not."""
        d = self._check(self.s.get(f"{self.base}/posts", params={"startDate": start, "endDate": end},
                                   timeout=30))
        return d.get("posts", []) if isinstance(d, dict) else d


# Postiz post state -> clips.csv status
STATES = {"DRAFT": "drafted", "QUEUE": "scheduled", "PUBLISHED": "posted", "ERROR": "error"}


def sync_statuses(sheet: Path) -> int:
    """Make clips.csv match Postiz: a clip whose posts were all deleted (or
    cancelled) in Postiz is ready to send again; otherwise its status follows
    Postiz (a draft you approved becomes scheduled or posted). Returns the
    number of clips changed. Read-only towards Postiz."""
    from datetime import datetime, timedelta

    from .export import read_sheet, write_sheet
    rows = read_sheet(sheet)
    sent = [r for r in rows if r.get("postiz_post_ids") and r.get("status") in ("drafted", "scheduled", "posted", "error")]
    if not sent:
        return 0
    dates = []
    for r in sent:
        try:
            dates.append(datetime.fromisoformat((r.get("posted_at") or "").replace("Z", "+00:00")))
        except ValueError:
            pass
    if not dates:
        return 0
    start = (min(dates) - timedelta(days=2)).isoformat()
    end = (max(dates) + timedelta(days=2)).isoformat()
    posts = {str(p.get("id")): p for p in Postiz().list_posts(start, end)}
    changed = 0
    for r in sent:
        ids = [i for i in r["postiz_post_ids"].split(";") if i]
        alive = [posts[i] for i in ids if i in posts]
        if not alive:  # every post of this clip was deleted in Postiz
            r.update(status="ready", posted_at="", postiz_post_ids="")
            changed += 1
            continue
        states = {STATES.get(str(p.get("state") or "").upper(), "") for p in alive} - {""}
        status = next((s for s in ("posted", "error", "scheduled", "drafted") if s in states), r["status"])
        keep = ";".join(str(p.get("id")) for p in alive)
        if status != r["status"] or keep != r["postiz_post_ids"]:
            r.update(status=status, postiz_post_ids=keep)
            changed += 1
    if changed:
        write_sheet(sheet, rows)
    return changed


def settings_for(identifier: str, title: str) -> dict:
    """Per-platform settings. Tweak privacy/flags here."""
    if identifier == "youtube":
        # Vertical video under 3 min is classified as a Short automatically.
        yt_title = title if len(title) >= 2 else "Clip"
        return {"__type": "youtube", "title": yt_title[:100],
                "type": env("YOUTUBE_PRIVACY", "public"), "selfDeclaredMadeForKids": "no"}
    if identifier == "tiktok":
        return {"__type": "tiktok", "title": title[:90],
                # Unaudited TikTok apps may only post SELF_ONLY; switch after TikTok approves your app.
                "privacy_level": env("TIKTOK_PRIVACY", "SELF_ONLY"),
                "duet": True, "stitch": True, "comment": True,
                "brand_content_toggle": False, "brand_organic_toggle": False,
                "video_made_with_ai": False,
                # required by Postiz ("yes"/"no"); TikTok's own music on top of a clip with sound: no
                "autoAddMusic": "no",
                # UPLOAD = goes to your TikTok inbox to finish manually; DIRECT_POST = publish.
                "content_posting_method": env("TIKTOK_METHOD", "DIRECT_POST")}
    if identifier in ("instagram", "instagram-standalone"):
        # A single video with post_type "post" is published as a Reel.
        return {"__type": identifier, "post_type": "post", "collaborators": []}
    raise ValueError(identifier)


def pick_integrations(client: Postiz) -> list[dict]:
    wanted_ids = {i.strip() for i in (env("POSTIZ_INTEGRATION_IDS") or "").split(",") if i.strip()}
    chosen = []
    for integ in client.integrations():
        if integ.get("disabled") or integ.get("identifier") not in SUPPORTED:
            continue
        if wanted_ids and integ["id"] not in wanted_ids:
            continue
        chosen.append(integ)
    if not chosen:
        raise SystemExit("No connected YouTube/TikTok/Instagram channels found in Postiz. "
                         "Connect them in the Postiz UI, then run --list-integrations.")
    return chosen


def publish(video_dir: Path, mode: str, start: datetime, every: timedelta) -> None:
    manifest = read_manifest(video_dir)
    clips = [c for c in manifest.get("clips", []) if not c.get("posted")]
    if not clips:
        print("[publish] nothing new to post")
        return
    client = Postiz()
    integrations = pick_integrations(client)
    video_id = manifest.get("video_id") or video_dir.name.split("_")[0]

    when = start
    for clip in clips:
        media = client.upload(Path(clip["file"]))
        start_s = int(float(clip.get("start_in_original", clip["start"])))
        url = re.sub(r"([?&])t=\d+s?", r"\1", manifest.get("source_url") or "").rstrip("?&")
        url = f"{url}{'&' if '?' in url else '?'}t={start_s}s" if url else ""
        clip_id = f"{video_id}@{start_s}"
        body = {
            "type": mode,
            "date": when.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
            "shortLink": False,
            "tags": [],
            "posts": [{
                "integration": {"id": integ["id"]},
                "value": [{"content": post_text("youtube" if integ["identifier"] == "youtube" else "short",
                                                clip_id, clip["caption"], url, []),
                           "image": [{"id": media["id"], "path": media["path"]}]}],
                "settings": settings_for(integ["identifier"], clip["caption"]),
            } for integ in integrations],
        }
        result = client.create_posts(body)
        clip.update(posted=True, postiz=result, scheduled_for=body["date"], mode=mode)
        write_manifest(video_dir, manifest)
        print(f"[publish] clip #{clip['index']} -> {len(integrations)} channels, {mode} @ {body['date']}")
        when += every


def publish_sheet(mode: str, start: datetime, every: timedelta, only_account: str | None = None,
                  clip_ids: list[str] | None = None, times: list[datetime] | None = None) -> None:
    """Publish from ~/Desktop/Clipping/clips.csv: every row with status "ready" and an
    account goes to that account's Postiz channels (accounts.json). Rows are
    updated with their new status so nothing is posted twice."""
    from .export import ensure_library, read_sheet, write_sheet

    root = ensure_library()
    accounts = {k: v for k, v in json.loads((root / "accounts.json").read_text(encoding="utf-8-sig")).items()
                if not k.startswith("_")}
    sheet = root / "clips.csv"
    rows = read_sheet(sheet)
    todo = [r for r in rows if r.get("status", "").strip().lower() == "ready" and r.get("account", "").strip()]
    if only_account:
        todo = [r for r in todo if only_account in [a.strip() for a in r["account"].split(";")]]
    if clip_ids is not None:  # the app sends the clips you ticked, in the order you ticked them
        order = {cid: k for k, cid in enumerate(clip_ids)}
        todo = sorted((r for r in todo if r["clip_id"] in order), key=lambda r: order[r["clip_id"]])
    missing = [r for r in todo if not (root / r["file"]).is_file()]
    for r in missing:
        print(f"[publish] {r['clip_id']}: file not found ({r['file']}); skipped")
    todo = [r for r in todo if r not in missing]
    if not todo:
        print("[publish] no rows with status 'ready' and an account in clips.csv")
        return

    client = Postiz()
    by_id = {i["id"]: i for i in client.integrations() if not i.get("disabled")}
    times = list(times or [])  # exact times (best-time scheduling), one per clip posted
    when = times.pop(0) if times else start
    for row in todo:
        names = [a.strip() for a in row["account"].split(";") if a.strip()]
        unknown = [n for n in names if n not in accounts]
        if unknown:
            print(f"[publish] {row['clip_id']}: unknown account(s) {unknown} — add to accounts.json; skipped")
            continue
        # sets may share a channel: post to each channel once
        ids = list(dict.fromkeys(i for n in names for i in accounts[n].get("postiz_integration_ids", [])))
        targets = [by_id[i] for i in ids if i in by_id and by_id[i].get("identifier") in SUPPORTED]
        if not targets:
            print(f"[publish] {row['clip_id']}: no connected YouTube/TikTok/Instagram channels for {names}; skipped")
            continue
        media = client.upload(root / row["file"])

        def text_for(t: dict) -> str:
            # YouTube: the description template; TikTok/Instagram: the caption template.
            # Brand hashtags come from the account sets this channel belongs to.
            brand = [tag for n in names if t["id"] in accounts[n].get("postiz_integration_ids", [])
                     for tag in accounts[n].get("hashtags", [])]
            platform = "youtube" if t["identifier"] == "youtube" else "short"
            return post_text(platform, row["clip_id"], row["caption"], row["source_url"], brand)

        body = {
            "type": mode,
            "date": when.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
            "shortLink": False,
            "tags": [],
            "posts": [{
                "integration": {"id": t["id"]},
                "value": [{"content": text_for(t), "image": [{"id": media["id"], "path": media["path"]}]}],
                "settings": settings_for(t["identifier"], row["caption"]),
            } for t in targets],
        }
        result = client.create_posts(body)
        row["status"] = {"draft": "drafted", "schedule": "scheduled", "now": "posted"}[mode]
        row["posted_at"] = body["date"]
        row["postiz_post_ids"] = ";".join(str(r.get("postId", "")) for r in result if isinstance(r, dict))
        write_sheet(sheet, rows)  # save after each clip
        print(f"[publish] {row['clip_id']} -> {', '.join(names)} ({len(targets)} channels), {mode} @ {body['date']}")
        when = times.pop(0) if times else when + every


def main() -> None:
    load_env()
    ap = argparse.ArgumentParser()
    ap.add_argument("video_dir", type=Path, nargs="?")
    ap.add_argument("--sheet", action="store_true",
                    help="publish rows marked 'ready' in ~/Desktop/Clipping/clips.csv to their accounts")
    ap.add_argument("--account", help="with --sheet: only this account")
    ap.add_argument("--clip-ids", help="with --sheet: only these clip_ids (comma-separated)")
    ap.add_argument("--mode", choices=["draft", "schedule", "now"], default=env("POST_MODE", "draft"))
    ap.add_argument("--start", help="ISO time of first post (UTC). Default: 1 hour from now")
    ap.add_argument("--every-hours", type=float, default=float(env("POST_EVERY_HOURS", "6")))
    ap.add_argument("--at", help="with --sheet: exact ISO times, comma-separated, one per clip "
                                 "(the app's best-time scheduling); --every-hours after they run out")
    ap.add_argument("--list-integrations", action="store_true")
    a = ap.parse_args()

    if a.list_integrations:
        for i in Postiz().integrations():
            print(json.dumps({k: i.get(k) for k in ("id", "identifier", "name", "profile", "disabled")}))
        return
    start = (datetime.fromisoformat(a.start.replace("Z", "+00:00")) if a.start
             else datetime.now(timezone.utc) + timedelta(hours=1)).astimezone(timezone.utc)
    if a.sheet:
        ids = list(dict.fromkeys(i.strip() for i in a.clip_ids.split(",") if i.strip())) if a.clip_ids else None
        times = [datetime.fromisoformat(t.strip().replace("Z", "+00:00")).astimezone(timezone.utc)
                 for t in (a.at or "").split(",") if t.strip()]
        publish_sheet(a.mode, times[0] if times else start, timedelta(hours=a.every_hours),
                      a.account, ids, times)
        return
    if not a.video_dir:
        ap.error("video_dir is required (or use --sheet)")
    publish(a.video_dir.resolve(), a.mode, start, timedelta(hours=a.every_hours))


if __name__ == "__main__":
    main()
