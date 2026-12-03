"""Saved social accounts and profile-directed Telegram delivery with fake bots."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pipeline import app, telegram_delivery


class SetProfilesTest(unittest.TestCase):
    def test_social_accounts_and_profiles_persist_together(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "accounts.json"
            path.write_text(json.dumps({"_comment": {"text": "keep"}}), encoding="utf-8")
            with patch.object(app, "_accounts_file", return_value=path), patch("pipeline.cloud_store.configured", return_value=False):
                app.save_social_accounts([{"id": "youtube_12345", "platform": "youtube", "name": "Windah Clipped", "handle": "@windahclipped"}])
                app.save_accounts({"Windah set": {"ids": [], "streamers": ["Windah Basudara"],
                                                  "hashtags": ["#windah"], "account_ids": ["youtube_12345"],
                                                  "telegram_bot": "Windah Basudara"}})
                self.assertEqual(app.load_social_accounts()[0]["name"], "Windah Clipped")
                self.assertEqual(app.load_social_accounts()[0]["handle"], "@windahclipped")
                self.assertEqual(app.load_accounts()["Windah set"]["telegram_bot"], "Windah Basudara")
                self.assertIn("_comment", json.loads(path.read_text(encoding="utf-8")))
                app.save_social_accounts([])
                self.assertEqual(app.load_accounts()["Windah set"]["account_ids"], [])

    def test_manual_send_uses_each_profiles_bot_and_platform(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "clip.mp4").write_bytes(b"fake clip")
            row = {"clip_id": "clip@1", "file": "clip.mp4", "channel": "Unrelated source",
                   "caption": "Clip", "source_url": "https://example.test/video"}
            profiles = {
                "YouTube set": {"account_ids": ["youtube_12345"], "telegram_bot": "Bot A", "hashtags": []},
                "TikTok set": {"account_ids": ["tiktok_12345"], "telegram_bot": "Bot B", "hashtags": []},
            }
            social = [{"id": "youtube_12345", "platform": "youtube", "name": "YT account"},
                      {"id": "tiktok_12345", "platform": "tiktok", "name": "TT account"}]
            calls = []

            def fake_call(token, method, data=None, files=None):
                calls.append((token, method, data))
                return {"type": "private"} if method == "getChat" else {"message_id": len(calls)}

            plan = {"manual": True, "sets": ["YouTube set", "TikTok set"], "account": "",
                    "clips": [{"id": "clip@1", "title": "Clip"}]}
            with patch.object(telegram_delivery, "WORK", root), \
                 patch.object(telegram_delivery, "library_root", return_value=root), \
                 patch.object(telegram_delivery, "read_sheet", return_value=[row]), \
                 patch.object(telegram_delivery, "destinations", return_value={"bot a": ("wrong_env_route", "99")}), \
                 patch("pipeline.telegram_bots.routes", return_value={"bot a": ("token_a", "11"), "bot b": ("token_b", "22")}), \
                 patch.object(app, "load_accounts", return_value=profiles), \
                 patch.object(app, "load_social_accounts", return_value=social), \
                 patch.object(telegram_delivery, "video_copy", side_effect=lambda path, _: path), \
                 patch.object(telegram_delivery, "video_details", return_value={}), \
                 patch.object(telegram_delivery, "hashtags", return_value=[]), \
                 patch.object(telegram_delivery, "post_text", side_effect=lambda kind, *_: kind), \
                 patch.object(telegram_delivery, "call", side_effect=fake_call), \
                 patch("pipeline.posting_calendar.record_calendar"):
                telegram_delivery.deliver(plan)

            videos = [(token, data["chat_id"]) for token, method, data in calls if method == "sendVideo"]
            self.assertEqual(videos, [("token_a", "11"), ("token_b", "22")])
            messages = [(token, data["text"]) for token, method, data in calls if method == "sendMessage"]
            self.assertEqual(sum("YouTube" in text for token, text in messages if token == "token_a"), 3)
            self.assertEqual(sum("TikTok" in text for token, text in messages if token == "token_b"), 1)


if __name__ == "__main__":
    unittest.main()
