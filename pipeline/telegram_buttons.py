"""Buttons under each clip the bot sends: ✅ Posted, ⏰ +1 day, ❌ Skip, per platform.

Telegram keeps a button tap for 24 hours. While Clipping Studio runs, a
background thread asks each saved bot for new taps every few seconds (no
webhook, nothing public) and applies them:
  ✅ Posted  marks that platform posted in the calendar; when every platform of
             the clip is posted, the clip's status becomes "posted"
  ⏰ +1 day  moves that platform's reminder one day later
  ❌ Skip    takes that platform off the calendar
Only taps from the bot's own private chat are accepted. The buttons then
change to show what happened.
"""
from __future__ import annotations

import json
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

PREFIX = "cs1"
PLATFORMS = {"y": "youtube", "t": "tiktok"}
CODES = {v: k for k, v in PLATFORMS.items()}
NAMES = {"youtube": "YouTube", "tiktok": "TikTok"}


def callback(action: str, platform: str, clip_id: str) -> str:
    data = f"{PREFIX}|{action}|{CODES.get(platform, 'y')}|{clip_id}"
    return data if len(data.encode()) <= 64 else f"{PREFIX}|n|y|"  # Telegram's limit


def keyboard(clip_id: str, targets: list[dict]) -> dict:
    """One row per platform: the three buttons, or what was done with it."""
    rows, seen = [], set()
    for t in targets:
        platform = t.get("platform")
        if platform not in CODES or platform in seen:
            continue
        seen.add(platform)
        name = NAMES[platform]
        if t.get("posted"):
            rows.append([{"text": f"✅ {name} posted", "callback_data": callback("n", platform, clip_id)}])
        elif t.get("skipped"):
            rows.append([{"text": f"❌ {name} skipped", "callback_data": callback("n", platform, clip_id)}])
        else:
            rows.append([{"text": f"✅ Posted · {name}", "callback_data": callback("p", platform, clip_id)},
                         {"text": "⏰ +1 day", "callback_data": callback("t", platform, clip_id)},
                         {"text": "❌ Skip", "callback_data": callback("s", platform, clip_id)}])
    return {"inline_keyboard": rows}


def parse(data: str) -> tuple[str, str, str] | None:
    parts = (data or "").split("|", 3)
    if len(parts) != 4 or parts[0] != PREFIX or parts[1] not in "ptsn" or parts[2] not in PLATFORMS:
        return None
    return parts[1], PLATFORMS[parts[2]], parts[3]


def _stamp(value: str) -> str:
    return datetime.fromisoformat(value).strftime("%a %d %b, %H:%M")


def apply(action: str, platform: str, clip_id: str) -> tuple[str, list[dict]]:
    """Do what a button says. Returns (the reply shown in Telegram, the clip's
    platforms as they are now, for redrawing the buttons)."""
    from .posting_calendar import _save, _saved
    saved = _saved()
    entry = saved.get(clip_id)
    target = next((t for t in (entry or {}).get("targets", []) if t.get("platform") == platform), None)
    name = NAMES[platform]
    if action == "p":
        if target is not None:
            target["posted"] = datetime.now(timezone.utc).isoformat()
            _save(saved)
        targets = (entry or {}).get("targets", [])
        if not targets or all(t.get("posted") or t.get("skipped") for t in targets):
            mark_clip_posted(clip_id)
        return f"Marked as posted on {name} ✅", list(targets) or [{"platform": platform, "posted": True}]
    if entry is None or target is None:
        return "That reminder isn't in the calendar any more.", (entry or {}).get("targets", [])
    if action == "t":
        from .posting_calendar import move_target
        old = target.get("when") or entry["when"]
        new = (datetime.fromisoformat(old) + timedelta(days=1)).isoformat()
        entry, _ = move_target(clip_id, platform, target.get("account", ""), new)
        return f"{name}: moved to {_stamp(new)} ⏰", entry.get("targets", [])
    if action == "s":
        target["skipped"] = datetime.now(timezone.utc).isoformat()
        _save(saved)
        return f"{name}: skipped, it's off the calendar ❌", entry.get("targets", [])
    return "", entry.get("targets", [])


def mark_clip_posted(clip_id: str) -> None:
    """The clip's row in clips.csv: posted, now."""
    from .export import library_root, read_sheet, write_sheet
    path = library_root() / "clips.csv"
    rows = read_sheet(path)
    for row in rows:
        if row.get("clip_id") == clip_id and row.get("status", "").lower() != "posted":
            row["status"] = "posted"
            row["posted_at"] = row.get("posted_at") or datetime.now(timezone.utc).isoformat()
            write_sheet(path, rows)
            return


def handle(token: str, chat: str, update: dict) -> bool:
    """One update from getUpdates. True when it was a button tap we acted on."""
    from .telegram_delivery import call
    query = update.get("callback_query")
    if not query:
        message = update.get("message") or {}
        if message.get("chat", {}).get("type") == "private":  # kept for "Find my ID" in the app
            SEEN.setdefault(token, {})[str(message["chat"]["id"])] = message["chat"]
        return False
    message = query.get("message") or {}
    # only the private chat the bot was saved for (its user id is that chat id)
    if str(message.get("chat", {}).get("id")) != chat or str(query.get("from", {}).get("id")) != chat:
        return False
    parsed = parse(query.get("data", ""))
    text, targets = "", []
    if parsed and parsed[0] != "n":
        try:
            text, targets = apply(*parsed)
        except (ValueError, OSError) as e:
            text = f"Couldn't do that: {str(e)[:150]}"
    try:  # a tap older than ~15 minutes can't be answered any more; the action still counts
        call(token, "answerCallbackQuery", {"callback_query_id": query["id"], "text": text[:190]})
    except ValueError:
        pass
    if parsed and parsed[0] != "n" and targets and message.get("message_id"):
        try:
            call(token, "editMessageReplyMarkup", {"chat_id": chat, "message_id": message["message_id"],
                                                   "reply_markup": json.dumps(keyboard(parsed[2], targets))})
        except ValueError:
            pass
    if text:
        # the app's Windows console may not print emoji
        print(f"[telegram] button: {text}".encode("ascii", "ignore").decode().strip(), flush=True)
    return bool(parsed and parsed[0] != "n")


SEEN: dict[str, dict[str, dict]] = {}  # token -> private chats that wrote to the bot


class Poller:
    """Checks every saved bot for button taps while the app runs."""

    def __init__(self, every: float = 3.0) -> None:
        self.every = every
        self.offsets: dict[str, int] = {}
        self.pause = threading.Lock()
        self.thread: threading.Thread | None = None

    def start(self) -> None:
        if self.thread is None:
            self.thread = threading.Thread(target=self._loop, daemon=True, name="telegram-buttons")
            self.thread.start()

    @contextmanager
    def paused(self):
        """While the app reads a bot's updates itself (Find my ID)."""
        with self.pause:
            yield

    def poll_once(self) -> int:
        from .telegram_bots import routes
        from .telegram_delivery import call
        done = 0
        with self.pause:
            for token, chat in routes().values():
                params = {"timeout": 0, "allowed_updates": '["message","callback_query"]'}
                if token in self.offsets:
                    params["offset"] = self.offsets[token]
                for update in call(token, "getUpdates", params):
                    self.offsets[token] = update["update_id"] + 1
                    done += handle(token, chat, update)
        return done

    def _loop(self) -> None:
        while True:
            try:
                self.poll_once()
                time.sleep(self.every)
            except Exception:  # noqa: BLE001  offline, a bot removed: try again later
                time.sleep(20)


POLLER = Poller()
