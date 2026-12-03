"""Metadata migration and direct analytics regression checks; no live services."""
import csv
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pipeline import channel_analytics, cloud_store, export, migrate_supabase


class CloudMigrationTests(unittest.TestCase):
    def test_cloud_clip_updates_do_not_touch_csv(self):
        with tempfile.TemporaryDirectory() as directory:
            csv_path = Path(directory) / "clips.csv"
            csv_path.write_text("original", encoding="utf-8")
            rows = [{"clip_id": "source@12", "caption": "edited"}]
            with patch.object(export, "library_root", return_value=Path(directory)), patch.object(
                    cloud_store, "configured", return_value=True), patch.object(
                    cloud_store, "read_collection", return_value={"source@12": rows[0]}), patch.object(
                    cloud_store, "replace_collection") as replace:
                self.assertEqual(export.read_sheet(csv_path), rows)
                export.write_sheet(csv_path, rows)
                replace.assert_called_once_with("clips", {"source@12": rows[0]})
            self.assertEqual(csv_path.read_text(encoding="utf-8"), "original")

    def test_isolated_csv_stays_local_with_cloud_configured(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "clips.csv"
            path.write_text("clip_id,caption\nsource@1,local\n", encoding="utf-8")
            with patch.object(export, "library_root", return_value=Path(directory) / "real_library"), patch.object(
                    cloud_store, "configured", return_value=True), patch.object(
                    cloud_store, "read_collection") as remote:
                self.assertEqual(export.read_sheet(path)[0]["caption"], "local")
                remote.assert_not_called()

    def test_migration_preserves_clip_and_edit_timestamps(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with (root / "clips.csv").open("w", newline="", encoding="utf-8-sig") as file:
                writer = csv.DictWriter(file, fieldnames=["clip_id", "caption", "posted_at"])
                writer.writeheader();writer.writerow({"clip_id": "source@12", "caption": "manual", "posted_at": "2026-11-30T12:00:00+07:00"})
            (root / "edits.json").write_text(json.dumps([{"id": "123", "saved": 123.5, "edit": {"ranges": []}}]), encoding="utf-8")
            (root / "posting_calendar.json").write_text(json.dumps([{"clip_id": "source@12", "when": "2026-12-04T15:00:00+07:00"}]), encoding="utf-8")
            with patch.object(migrate_supabase, "library_root", return_value=root):
                records = migrate_supabase.local_records()
            self.assertEqual(records["clips"]["source@12"]["posted_at"], "2026-11-30T12:00:00+07:00")
            self.assertEqual(records["edits"]["123"]["saved"], 123.5)
            self.assertEqual(records["calendar"]["source@12"]["when"], "2026-12-04T15:00:00+07:00")

    def test_cloud_clips_flag_files_missing_from_pc(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "kept.mp4").write_bytes(b"x")
            rows = [{"clip_id": "a@1", "file": "kept.mp4"}, {"clip_id": "a@2", "file": "deleted.mp4"},
                    {"clip_id": "a@3", "file": ""}]
            with patch.object(export, "library_root", return_value=root), patch.object(
                    cloud_store, "configured", return_value=True), patch.object(
                    cloud_store, "replace_collection") as replace:
                export.write_sheet(root / "clips.csv", rows)
                sent = replace.call_args.args[1]
                self.assertEqual({k: v["on_pc"] for k, v in sent.items()}, {"a@1": "1", "a@2": "0", "a@3": "0"})
                self.assertFalse(export.mark_on_pc(rows))

    def test_calendar_keeps_every_platform_a_clip_is_sent_to(self):
        from pipeline import posting_calendar
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            rows = {"v@12": {"caption": "Clip", "channel": "Windah"}}
            item = [{"id": "v@12", "title": "Clip", "when": "2026-12-05T19:00:00+07:00"}]
            with patch.object(posting_calendar, "library_root", return_value=root), patch.object(
                    cloud_store, "configured", return_value=False):
                # two set profiles in one send: YouTube first, then TikTok
                posting_calendar.record_calendar(item, rows, {"v@12": [{"platform": "youtube", "account": "WC"}]})
                posting_calendar.record_calendar(item, rows, {"v@12": [{"platform": "tiktok", "account": "WC"},
                                                                       {"platform": "youtube", "account": "WC"}]})
                entry = posting_calendar.load_calendar()[0]
                self.assertEqual(sorted(t["platform"] for t in entry["targets"]), ["tiktok", "youtube"])
                # a new posting time replaces the earlier accounts instead of piling up
                moved = [{**item[0], "when": "2026-12-06T12:00:00+07:00"}]
                posting_calendar.record_calendar(moved, rows, {"v@12": [{"platform": "tiktok", "account": "WC"}]})
                self.assertEqual(posting_calendar.load_calendar()[0]["targets"], [{"platform": "tiktok", "account": "WC"}])

    def test_migration_preserves_registered_accounts_and_set_profiles(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "clips.csv").write_text("clip_id,caption\n", encoding="utf-8")
            (root / "accounts.json").write_text(json.dumps({
                "_social_accounts": {"items": [{"id": "youtube_12345", "platform": "youtube", "name": "Windah Clipped"}]},
                "Windah set": {"account_ids": ["youtube_12345"], "telegram_bot": "Windah Basudara"},
                "_comment": {"text": "local only"},
            }), encoding="utf-8")
            with patch.object(migrate_supabase, "library_root", return_value=root):
                records = migrate_supabase.local_records()
            self.assertEqual(records["accounts"]["_social_accounts"]["items"][0]["name"], "Windah Clipped")
            self.assertEqual(records["accounts"]["Windah set"]["telegram_bot"], "Windah Basudara")
            self.assertNotIn("_comment", records["accounts"])

    def test_video_links_reject_unrelated_hosts(self):
        self.assertEqual(channel_analytics.video_id("https://youtu.be/AbCdEfGhI12", "youtube"), "AbCdEfGhI12")
        self.assertEqual(channel_analytics.video_id("https://www.tiktok.com/@owner/video/123456", "tiktok"), "123456")
        with self.assertRaises(ValueError):
            channel_analytics.video_id("https://youtube.com.evil.example/watch?v=AbCdEfGhI12", "youtube")


if __name__ == "__main__":
    unittest.main()
