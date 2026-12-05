"""Local record of Telegram reminder dates for manual uploads."""
from __future__ import annotations

import json
from datetime import datetime, timezone

from .export import library_root


def _path():
    return library_root() / "posting_calendar.json"


def load_calendar() -> list[dict]:
    from .cloud_store import configured, read_collection
    if configured():
        return sorted(read_collection("calendar").values(), key=lambda e: e.get("when", ""))
    try:
        entries = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return entries if isinstance(entries, list) else []


def record_calendar(clips: list[dict], rows: dict[str, dict], targets: dict[str, list[dict]] | None = None) -> None:
    """Keep the latest confirmed reminder for each clip, without bot credentials.
    `targets` lists the platform accounts each clip goes to; a clip sent through
    several set profiles at the same time keeps all of their accounts."""
    if not any(item.get("when") for item in clips):
        return
    saved = {entry["clip_id"]: entry for entry in load_calendar()
             if isinstance(entry, dict) and isinstance(entry.get("clip_id"), str)}
    sent_at = datetime.now(timezone.utc).isoformat()
    for item in clips:
        if not item.get("when"):
            continue
        when = datetime.fromisoformat(item["when"])
        if when.tzinfo is None:
            raise ValueError("Posting time needs a time zone.")
        row = rows[item["id"]]
        entry = {"clip_id": item["id"], "title": item["title"] or row.get("caption") or "Clip",
                 "channel": row.get("channel") or "", "when": when.isoformat(), "sent_at": sent_at}
        earlier = saved.get(item["id"], {})
        merged = (earlier.get("targets", []) if earlier.get("when") == entry["when"] else []) + \
            list((targets or {}).get(item["id"], []))
        unique = list({(t.get("platform"), t.get("account")): t for t in merged
                       if isinstance(t, dict) and t.get("platform") in {"youtube", "tiktok"}}.values())
        if unique:
            entry["targets"] = [_target(t) for t in unique]
        saved[item["id"]] = entry
    _save(saved)


def _target(t: dict) -> dict:
    """What a calendar target keeps: where it goes, the bot's name (never its token),
    the clip's message in that chat, and its own time when it was moved on its own."""
    out = {"platform": t["platform"], "account": t.get("account", "")}
    for k in ("bot", "message", "when", "posted", "skipped"):
        if t.get(k):
            out[k] = t[k]
    return out


def _saved() -> dict[str, dict]:
    return {entry["clip_id"]: entry for entry in load_calendar()
            if isinstance(entry, dict) and isinstance(entry.get("clip_id"), str)}


def _when(value: str) -> str:
    when = datetime.fromisoformat(value)
    if when.tzinfo is None:
        raise ValueError("Posting time needs a time zone.")
    return when.isoformat()


def _find(saved: dict[str, dict], clip_id: str, platform: str, account: str) -> tuple[dict, dict | None]:
    entry = saved.get(clip_id)
    if not entry:
        raise ValueError("That reminder isn't in the calendar any more.")
    if not platform:  # an old reminder without platforms: the whole entry
        return entry, None
    for t in entry.get("targets", []):
        if t.get("platform") == platform and t.get("account", "") == account:
            return entry, t
    raise ValueError("That platform isn't part of this reminder any more.")


def move_target(clip_id: str, platform: str, account: str, when: str) -> tuple[dict, str]:
    """Give one platform of a sent reminder a new time (or the whole reminder when it has
    no platforms). Returns (the entry, the time it had before)."""
    saved = _saved()
    entry, target = _find(saved, clip_id, platform, account)
    new = _when(when)
    if target is None:
        old, entry["when"] = entry["when"], new
    else:
        old = target.get("when") or entry["when"]
        if new == entry["when"]:
            target.pop("when", None)
        else:
            target["when"] = new
    _save(saved)
    return entry, old


def remove_target(clip_id: str, platform: str, account: str) -> tuple[dict, str]:
    """Take one platform off a reminder; the reminder goes when nothing is left."""
    saved = _saved()
    entry, target = _find(saved, clip_id, platform, account)
    old = (target or {}).get("when") or entry["when"]
    if target is not None:
        entry["targets"] = [t for t in entry["targets"] if t is not target]
    if target is None or not entry["targets"]:
        saved.pop(clip_id)
    _save(saved)
    return entry, old


def _save(saved: dict[str, dict]) -> None:
    from .cloud_store import configured, replace_collection
    if configured():
        replace_collection("calendar", saved)
        return
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(sorted(saved.values(), key=lambda e: e.get("when", "")),
                                    ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)
