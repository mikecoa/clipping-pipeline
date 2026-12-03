"""One-time Telegram registration without contacting or sending to Telegram."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pipeline import telegram_bots, telegram_delivery


class TelegramBotRegistryTest(unittest.TestCase):
    def test_register_encrypts_token_and_routes_streamer(self):
        token = "123456:" + "a" * 30
        with tempfile.TemporaryDirectory() as folder:
            registry = Path(folder) / "bots.json"
            with patch.object(telegram_bots, "_path", return_value=registry), patch.object(
                telegram_delivery, "call", side_effect=[
                    {"username": "sample_bot"}, {"type": "private"},
                ]
            ):
                saved = telegram_bots.register("Sample Streamer", token, "12345")
                self.assertEqual(saved["username"], "sample_bot")
                self.assertNotIn(token, registry.read_text(encoding="utf-8"))
                self.assertEqual(telegram_bots.list_bots()[0]["streamer"], "Sample Streamer")
                with patch.dict("os.environ", {}, clear=True):
                    self.assertEqual(telegram_delivery.destinations()["sample streamer"], (token, "12345"))
                telegram_bots.unregister("Sample Streamer")
                self.assertEqual(telegram_bots.list_bots(), [])

    def test_find_chats_only_returns_private_chats(self):
        token = "123456:" + "a" * 30
        with patch.object(telegram_delivery, "call", side_effect=[
            {"username": "sample_bot"},
            [{"message": {"chat": {"id": 5, "type": "private", "first_name": "Owner"}}},
             {"message": {"chat": {"id": -7, "type": "group"}}}],
        ]):
            self.assertEqual(telegram_bots.find_chats(token)["chats"], [{"id": "5", "name": "Owner"}])


if __name__ == "__main__":
    unittest.main()
