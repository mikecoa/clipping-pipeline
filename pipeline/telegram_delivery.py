"""Send finished clips to a private Telegram chat for manual posting."""
from __future__ import annotations

import hashlib
import html
import io
import json
import os
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

from .common import WORK, env, load_env
from .describe import hashtags, post_text, video_details
from .export import library_root, read_sheet


def destinations():
    """A default bot plus optional routes keyed by the exported source channel."""
    from .telegram_bots import routes as saved_routes
    routes = saved_routes()
    env_seen = set()
    default_chat = env("TELEGRAM_CHAT_ID", "")
    if env("TELEGRAM_BOT_TOKEN") and default_chat:
        routes[""] = (env("TELEGRAM_BOT_TOKEN"), default_chat)
    for setting, channel in os.environ.items():
        if setting.startswith("TELEGRAM_STREAMER_") and channel.strip():
            suffix = setting.removeprefix("TELEGRAM_STREAMER_")
            name = channel.strip().casefold()
            if name in env_seen:
                raise ValueError(f"Multiple Telegram routes for {channel}.")
            env_seen.add(name)
            token = env("TELEGRAM_BOT_TOKEN_" + suffix)
            chat = env("TELEGRAM_CHAT_ID_" + suffix) or default_chat
            if token and chat:
                routes[name] = (token, chat)
    return routes


def call(token, method, data=None, files=None):
    for attempt in range(4):
        try:
            response = requests.post(f"https://api.telegram.org/bot{token}/{method}", data=data,
                                     files=files, timeout=(15, 240), allow_redirects=False)
            result = response.json()
        except (requests.RequestException, ValueError):
            # requests exceptions can include the secret token in the URL.
            raise ValueError("Telegram did not confirm the request. Check your chat before retrying.") from None
        if result.get("ok"):
            return result["result"]
        if response.status_code == 429 and attempt < 3:
            time.sleep(max(1, int(result.get("parameters", {}).get("retry_after", 5))))
            for _, stream, _ in (files or {}).values():
                stream.seek(0)
            continue
        raise ValueError(f"Telegram: {result.get('description', 'request failed')}")


def key(*values):
    return hashlib.sha256(json.dumps(values, ensure_ascii=False).encode()).hexdigest()


def save_receipt(path, value):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value), encoding="utf-8")
    tmp.replace(path)


def video_copy(path, folder):
    if path.stat().st_size <= 49_000_000:
        return path
    from .captions import find_ffmpeg
    from .combine import _probe
    duration, _ = _probe(str(path))
    if duration <= 0:
        raise ValueError(f"Could not read the duration of {path.name}.")
    bitrate = int(46_000_000 * 8 / duration) - 128_000
    if bitrate < 180_000:
        raise ValueError(f"{path.name} is too long for a usable 50 MB Telegram copy.")
    out = Path(folder) / "delivery.mp4"
    print(f"Preparing a smaller Telegram copy of {path.name}")
    subprocess.run([find_ffmpeg(), "-loglevel", "error", "-y", "-i", str(path), "-map", "0:v:0",
                    "-map", "0:a:0?", "-c:v", "libx264", "-preset", "fast", "-b:v", str(bitrate),
                    "-maxrate", str(bitrate), "-bufsize", str(bitrate), "-c:a", "aac", "-b:a", "96k",
                    "-movflags", "+faststart", str(out)], check=True)
    if out.stat().st_size > 50_000_000:
        raise ValueError(f"The Telegram copy of {path.name} still exceeds 50 MB.")
    return out


def calendar(events):
    def escape(value):
        return value.replace("\\", "\\\\").replace("\r", "").replace("\n", "\\n").replace(",", "\\,").replace(";", "\\;")

    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Clipping Studio//TikTok reminders//EN"]
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    for uid, when, title, caption in events:
        start = when.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        lines.extend(["BEGIN:VEVENT", f"UID:{uid}@clipping-studio", f"DTSTAMP:{stamp}", f"DTSTART:{start}",
                      "SUMMARY:" + escape(title), "DESCRIPTION:" + escape(caption), "BEGIN:VALARM",
                      "TRIGGER:PT0M", "ACTION:DISPLAY", "DESCRIPTION:" + escape(title), "END:VALARM", "END:VEVENT"])
    lines.append("END:VCALENDAR")
    folded = []
    for line in lines:
        part = ""
        for char in line:
            if len((part + char).encode()) > 75:
                folded.append(part)
                part = " "
            part += char
        folded.append(part)
    return ("\r\n".join(folded) + "\r\n").encode()


def youtube_tags(details, channel, tags):
    """Comma-separated YouTube tags: channel, game names and the post's hashtags."""
    keywords = list(dict.fromkeys(filter(None, [details.get("channel") or channel, details.get("game"),
                    details.get("short"), *(t.lstrip("#") for t in hashtags(details, tags))])))
    return ", ".join(keywords)[:490]


def deliver(plan):
    from .app import load_accounts, load_social_accounts
    from .telegram_bots import routes as saved_bot_routes
    routes = destinations()
    saved_routes = saved_bot_routes()
    accounts = load_accounts()
    social = {row["id"]: row for row in load_social_accounts()}
    if plan.get("manual"):
        names = plan.get("sets", [])
        if not names:
            raise ValueError("Select a set profile before sending.")
        for name in names:
            profile = accounts.get(name)
            bot = str(profile.get("telegram_bot", "")).casefold() if profile else ""
            if not bot or bot not in saved_routes or not all(saved_routes[bot]):
                raise ValueError(f"Set profile {name} needs a registered Telegram bot.")
            if not any(identifier in social for identifier in profile.get("account_ids", [])):
                raise ValueError(f"Set profile {name} needs a YouTube or TikTok account.")
        for name in names:
            deliver({**plan, "manual": False, "profile": name, "sets": [name], "account": ""})
        return
    root = library_root().resolve()
    rows = {r["clip_id"]: r for r in read_sheet(root / "clips.csv")}
    sets = plan["sets"]
    brand = [tag for name in sets for tag in accounts.get(name, {}).get("hashtags", [])]
    receipts = WORK / "telegram-receipts"
    receipts.mkdir(parents=True, exist_ok=True)
    calendars = {}
    posted_to: dict[str, list[dict]] = {}  # clip id -> the platform accounts it goes to
    for item in plan["clips"]:
        cid = item["id"]
        row = rows.get(cid)
        if not row:
            raise ValueError(f"Clip {cid} is missing from the library.")
        source = row.get("channel", "").strip()
        profile_name = plan.get("profile", "")
        profile = accounts.get(profile_name, {}) if profile_name else {}
        route_name = profile.get("telegram_bot", "").casefold() if profile_name else source.casefold()
        token, chat = (saved_routes.get(route_name, (None, None)) if profile_name else
                       routes.get(route_name, routes.get("", (None, None))))
        if not token or not chat or not chat.isdecimal():
            raise ValueError(f"Configure a private Telegram bot and chat ID for {source or cid}, or a default bot.")
        destination = (token, chat)
        if destination not in calendars:
            if call(token, "getChat", {"chat_id": chat})["type"] != "private":
                raise ValueError("Choose a private Telegram conversation.")
            calendars[destination] = []
        path = (root / row["file"]).resolve()
        if not path.is_relative_to(root) or not path.is_file() or path.suffix.lower() != ".mp4":
            raise ValueError(f"Cannot find the exported MP4 for {cid}.")
        when = datetime.fromisoformat(item["when"]) if item.get("when") else None
        if when and when.tzinfo is None:
            raise ValueError("Posting time needs a time zone.")
        title = item["title"] or row["caption"] or path.stem
        matched = sets or [n for n, a in accounts.items() if row.get("channel") in a.get("streamers", [])]
        tags = brand if sets else [tag for n in matched for tag in accounts[n]["hashtags"]]
        chosen_accounts = [social[identifier] for identifier in profile.get("account_ids", []) if identifier in social]
        target = (" + ".join(f"{r['name']} ({'YouTube' if r['platform'] == 'youtube' else 'TikTok'})" for r in chosen_accounts)
                  if profile_name else plan["account"] or " + ".join(matched))
        label = title + ("\nStreamer: " + source if source else "")
        if profile_name:
            label += "\nSet profile: " + profile_name
        if target:
            label += "\nAccount: " + target
        if when:
            label += f"\nPost on {when:%a %d %b %Y, %H:%M (UTC%z)}"
        caption = post_text("short", cid, title, row["source_url"], tags)
        from .combine import with_chapters
        description = with_chapters(cid, post_text("youtube", cid, title, row["source_url"], tags))
        try:
            details = video_details(cid.split("@")[0])
        except Exception:
            details = {}
        texts = [("YouTube title", title[:100]), ("YouTube description", description),
                 ("YouTube tags", youtube_tags(details, row.get("channel"), tags)),
                 ("TikTok caption and hashtags", caption)]
        if profile_name:
            platforms = {r["platform"] for r in chosen_accounts}
            texts = [(field, value) for field, value in texts
                     if (field.startswith("YouTube") and "youtube" in platforms) or
                     (field.startswith("TikTok") and "tiktok" in platforms)]
        receipt_parts = (token.partition(":")[0], chat, cid, path.stat().st_mtime_ns, target, item.get("when"), texts)
        uid = key(*receipt_parts, profile_name) if profile_name else key(*receipt_parts)
        receipt = receipts / (uid + ".json")
        saved = json.loads(receipt.read_text()) if receipt.exists() else {}
        if "video" not in saved:
            with tempfile.TemporaryDirectory() as tmp:
                data = {"chat_id": chat, "caption": label, "supports_streaming": "true"}
                if profile_name and chosen_accounts:
                    # ✅ Posted / ⏰ +1 day / ❌ Skip per platform, handled by the app while it runs
                    from .telegram_buttons import keyboard
                    data["reply_markup"] = json.dumps(keyboard(cid, [{"platform": r["platform"]}
                                                                     for r in chosen_accounts]))
                with video_copy(path, tmp).open("rb") as video:
                    msg = call(token, "sendVideo", data, {"video": (path.name, video, "video/mp4")})
            saved["video"] = msg["message_id"]
            save_receipt(receipt, saved)
        if plan.get("covers") and "cover" not in saved:
            # a still for the TikTok cover or Shorts thumbnail, at full quality (as a file)
            from .covers import best_cover
            try:
                cover = best_cover(cid, path, title, plan.get("title_look"))
            except (OSError, ValueError, subprocess.SubprocessError, SystemExit) as e:
                print(f"[telegram] no cover for {cid}: {str(e)[:150]}")
            else:
                with cover.open("rb") as image:
                    msg = call(token, "sendDocument", {
                        "chat_id": chat, "caption": "Cover image (TikTok cover / Shorts thumbnail)",
                        "reply_parameters": json.dumps({"message_id": saved["video"]})},
                        {"document": (path.stem + " cover.jpg", image, "image/jpeg")})
                saved["cover"] = msg["message_id"]
                save_receipt(receipt, saved)
        for field, value in texts:
            if not value or field in saved:
                continue
            params = {"chat_id": chat, "reply_parameters": json.dumps({"message_id": saved["video"]})}
            if len(value.encode("utf-16-le")) // 2 + len(field) + 2 > 4096:
                msg = call(token, "sendDocument", {**params, "caption": field},
                           {"document": (field + ".txt", io.BytesIO(value.encode()), "text/plain")})
            else:
                msg = call(token, "sendMessage", {**params, "parse_mode": "HTML",
                           "text": f"<b>{field}</b>\n<pre>{html.escape(value)}</pre>"})
            saved[field] = msg["message_id"]
            save_receipt(receipt, saved)
        if profile_name:
            # the bot's saved name and the video's message, so a moved reminder can reply to it
            posted_to.setdefault(cid, []).extend({"platform": r["platform"], "account": r.get("name", ""),
                                                  "bot": route_name, "message": saved["video"]}
                                                 for r in chosen_accounts)
        if when:
            calendars[destination].append((uid, when, f"Post {title}" + (f" · {target}" if target else ""), caption))
        print(f"[telegram] delivered {cid}")
    for (token, chat), events in calendars.items():
        batch = receipts / (key(chat, [event[0] for event in events]) + ".calendar")
        if events and not batch.exists():
            call(token, "sendDocument", {"chat_id": chat, "caption": "Import into your phone calendar for posting reminders."},
                 {"document": ("posting-times.ics", io.BytesIO(calendar(events)), "text/calendar")})
            save_receipt(batch, True)
    from .posting_calendar import record_calendar

    record_calendar(plan["clips"], rows, posted_to)


def _route_for(target):
    """The saved bot (token, chat) a calendar target was sent through: the bot it
    recorded, else the bot of a set profile that holds that platform account."""
    from .app import load_accounts, load_social_accounts
    from .telegram_bots import routes as saved_bot_routes
    routes = saved_bot_routes()
    if target.get("bot") in routes:
        return routes[target["bot"]]
    social = {row["id"]: row for row in load_social_accounts()}
    for profile in load_accounts().values():
        held = [social[i] for i in profile.get("account_ids", []) if i in social]
        if any(r["platform"] == target.get("platform") and r.get("name", "") == target.get("account", "")
               for r in held):
            route = routes.get(str(profile.get("telegram_bot", "")).casefold())
            if route and all(route):
                return route
    return None


def notify_change(target, title, old, new=None):
    """Tell the bot's chat that a reminder moved (new) or was removed (new=None),
    as a reply to the clip's video when that message is known. False: no bot to tell."""
    route = _route_for(target or {})
    if not route:
        return False
    token, chat = route
    where = ""
    if target and target.get("platform"):
        where = f" · {'YouTube' if target['platform'] == 'youtube' else 'TikTok'}"
        where += f" ({target['account']})" if target.get("account") else ""
    stamp = lambda v: datetime.fromisoformat(v).strftime("%a %d %b %Y, %H:%M (UTC%z)")
    text = (f"<b>Posting time changed</b>{html.escape(where)}\n{html.escape(title)}\n"
            f"<s>{html.escape(stamp(old))}</s>\nNow: <b>{html.escape(stamp(new))}</b>" if new else
            f"<b>Reminder removed</b>{html.escape(where)}\n{html.escape(title)}\n"
            f"Was: {html.escape(stamp(old))}. No need to post this one then.")
    data = {"chat_id": chat, "parse_mode": "HTML", "text": text}
    if target and target.get("message"):
        data["reply_parameters"] = json.dumps({"message_id": target["message"],
                                               "allow_sending_without_reply": True})
    call(token, "sendMessage", data)
    return True


def deliver_exports(paths):
    """Only send the final library files produced by this job."""
    if not paths or env("TG_JOB_DELIVERY") != "1":
        return
    root = library_root()
    by_path = {(root / r["file"]).resolve(): r for r in read_sheet(root / "clips.csv") if r.get("file")}
    selected = []
    for path in dict.fromkeys(Path(p).resolve() for p in paths):
        if path not in by_path:
            raise ValueError(f"Exported {path.name}, but its library record is missing. Telegram delivery stopped.")
        selected.append({"id": by_path[path]["clip_id"], "title": by_path[path]["caption"]})
    print(f"[telegram] Sending {len(selected)} finished clip(s) to your private chat.")
    deliver({"sets": [], "account": "", "clips": selected})


if __name__ == "__main__":
    load_env()
    try:
        if sys.argv[1:2] == ["--chat-id"]:
            suffix = "_" + sys.argv[2].upper() if len(sys.argv) > 2 else ""
            token = env("TELEGRAM_BOT_TOKEN" + suffix, required=True)
            updates = call(token, "getUpdates", {"allowed_updates": '["message"]'})
            for chat in {m["message"]["chat"]["id"]: m["message"]["chat"] for m in updates
                         if m.get("message", {}).get("chat", {}).get("type") == "private"}.values():
                print(chat["id"], chat.get("first_name", ""), chat.get("username", ""))
            if not updates:
                print("Send /start in your private bot chat, then run this again.")
        else:
            if len(sys.argv) != 2:
                sys.exit("Use --chat-id [BOT_SUFFIX] for setup, or send clips from the app.")
            plan_path = Path(sys.argv[1]).resolve()
            if plan_path.parent != WORK.resolve() or not plan_path.match("telegram-plan-*.json"):
                sys.exit("Select clips in the app to create a delivery plan.")
            plan = json.loads(plan_path.read_text(encoding="utf-8"))
            plan_path.unlink()
            deliver(plan)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        sys.exit(str(exc))
