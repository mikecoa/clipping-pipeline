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
            entry["targets"] = [{"platform": t["platform"], "account": t.get("account", "")} for t in unique]
        saved[item["id"]] = entry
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
