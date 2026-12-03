"""One-time, non-destructive import of existing local library metadata."""
from __future__ import annotations

import argparse
import json

from .cloud_store import configured, read_collection, replace_collection
from .common import load_env
from .export import library_root


def local_records() -> dict[str, dict[str, dict]]:
    root = library_root()
    with (root / "clips.csv").open(newline="", encoding="utf-8-sig") as f:
        import csv
        clips = {row["clip_id"]: row for row in csv.DictReader(f) if row.get("clip_id")}

    def read_json(name, default):
        path = root / name
        return json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else default

    edits = read_json("edits.json", [])
    calendar = read_json("posting_calendar.json", [])
    stats = read_json("stats.json", {})
    accounts = read_json("accounts.json", {})
    links = read_json("analytics_links.json", {})
    discover = read_json("discover.json", {})
    return {
        "clips": clips,
        "edits": {str(e["id"]): e for e in edits if isinstance(e, dict) and e.get("id")},
        "calendar": {e["clip_id"]: e for e in calendar if isinstance(e, dict) and e.get("clip_id")},
        "stats": {k: v for k, v in stats.items() if isinstance(v, dict)},
        "accounts": {k: v for k, v in accounts.items() if isinstance(v, dict)
                     and (k == "_social_accounts" or not k.startswith("_") and k != "ExampleAccount")},
        "links": {k: v for k, v in links.items() if isinstance(v, dict)},
        "discover": {"settings": discover} if isinstance(discover, dict) and discover else {},
    }


def main() -> None:
    load_env()
    parser = argparse.ArgumentParser(description="Import local metadata into an empty Supabase project")
    parser.add_argument("--apply", action="store_true", help="write to Supabase; default is a dry run")
    args = parser.parse_args()
    if not configured():
        parser.error("Set the three SUPABASE settings in .env first.")
    source = local_records()
    pending = {}
    for name, records in source.items():
        existing = read_collection(name)
        print(f"{name}: local={len(records)}, cloud={len(existing)}")
        if existing and existing != records:
            raise SystemExit(f"Stopped: cloud {name} differs from local data; no local data was changed.")
        pending[name] = records if not existing else {}
    if not args.apply:
        print("Dry run only. Run again with --apply to import.")
        return
    for name, records in pending.items():
        if records:
            replace_collection(name, records)
            if len(read_collection(name)) != len(records):
                raise SystemExit(f"Verification failed for {name}; local files remain untouched.")
    print("Import verified. Local files remain as a backup. Restart Clipping Studio to use Supabase.")


if __name__ == "__main__":
    main()
