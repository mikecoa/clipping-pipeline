"""Chat spikes, Telegram buttons and compilation chapters; no live services."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pipeline import chat, combine, comments, posting_calendar, telegram_buttons


def line(ms, text=None, emoji=None):
    runs = ([{"text": text}] if text else []) + ([{"emoji": emoji}] if emoji else [])
    return {"replayChatItemAction": {"videoOffsetTimeMsec": str(ms), "actions": [
        {"addChatItemAction": {"item": {"liveChatTextMessageRenderer": {"message": {"runs": runs}}}}}]}}


class ChatSpikeTests(unittest.TestCase):
    def test_messages_and_emotes_are_read(self):
        self.assertEqual(chat.message_text(line(12500, "WKWKWK")), (12.5, "WKWKWK"))
        emote = {"emojiId": "UCx/abc", "shortcuts": [":face-purple-crying:"], "isCustomEmoji": True}
        self.assertEqual(chat.message_text(line(1000, emoji=emote))[1], ":face-purple-crying:")
        self.assertEqual(chat.message_text(line(1000, emoji={"emojiId": "😂"}))[1], "😂")
        self.assertIsNone(chat.message_text({"replayChatItemAction": {"videoOffsetTimeMsec": "x"}}))
        self.assertTrue(chat.LAUGH.search(":face-purple-crying:"))

    def test_a_burst_of_laughs_is_a_laugh_spike_before_its_peak(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "chat.live_chat.json"
            rows = [line(t * 1000, "ok lanjut") for t in range(0, 1200, 20)]       # quiet chat
            rows += [line(600_000 + i * 300, "wkwkwkwk ngakak") for i in range(60)]  # 18 s of laughing at 10:00
            rows.sort(key=lambda r: int(r["replayChatItemAction"]["videoOffsetTimeMsec"]))
            path.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
            found = chat.analyse(path, 1200)
        top = found[0]
        self.assertEqual(top["kind"], "laugh")
        self.assertTrue(600 <= top["peak"] <= 620)
        self.assertEqual((top["start"], top["end"]), (top["peak"] - chat.LEAD, top["peak"] + chat.TAIL))
        self.assertEqual(top["score"], 1.0)
        self.assertIn("wkwkwk ×60", top["said"])
        self.assertNotIn("lanjut", " ".join(top["said"]))

    def test_filler_words_are_left_out(self):
        self.assertEqual(chat._tokens("di sini aja WKWKWKWK 😂"), ["sini", "wkwkwk", "😂"])


class CommentTagTests(unittest.TestCase):
    def test_times_in_a_comment_are_read_with_their_words(self):
        self.assertEqual(comments.stamps("7:10 nih buat klip 😂"), [(430.0, "nih buat klip 😂")])
        self.assertEqual(comments.stamps("1:02:33 fail - 2:05 intro"), [(3753.0, "fail"), (125.0, "intro")])
        self.assertEqual(comments.stamps("lucu banget 7:10"), [(430.0, "lucu banget")])
        self.assertEqual(comments.stamps("skor 3:1 jam 12:345 99:99"), [])
        self.assertEqual(comments.stamps("9:00 later", duration=300), [])

    def test_liked_tags_close_together_are_one_moment(self):
        got = comments.moments([
            {"text": "7:10 nih buat klip 😂", "like_count": 371},
            {"text": "7:12 wkwk", "like_count": 3},
            {"text": "25:30 karet", "like_count": 20},
            {"text": "0:10 a 1:00 b 2:00 c 3:00 d", "like_count": 0, "author_is_uploader": True},
        ], duration=3600)
        self.assertEqual(len(got), 2)
        top = got[0]
        self.assertEqual((top["tag"], top["comments"], top["likes"], top["score"]), (430.0, 2, 374, 1.0))
        self.assertEqual((top["start"], top["end"]), (430 - comments.LEAD, 430 + comments.TAIL))
        self.assertEqual(top["quote"], "nih buat klip 😂")
        self.assertLess(got[1]["score"], 1)


class ButtonTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        root = Path(self.dir.name)
        (root / "clips.csv").write_text("clip_id,caption,status,posted_at\nv@12,Clip,ready,\n", encoding="utf-8")
        self.patches = [patch.object(posting_calendar, "library_root", return_value=root),
                        patch("pipeline.export.library_root", return_value=root),
                        patch("pipeline.cloud_store.configured", return_value=False)]
        for p in self.patches:
            p.start()
        posting_calendar.record_calendar([{"id": "v@12", "title": "Clip", "when": "2026-12-09T19:00:00+07:00"}],
                                         {"v@12": {}}, {"v@12": [{"platform": "youtube", "account": "WC"},
                                                                 {"platform": "tiktok", "account": "WC"}]})

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.dir.cleanup()

    def test_keyboard_has_a_row_per_platform_and_fits_telegram(self):
        kb = telegram_buttons.keyboard("QSPPyA1736U@772j7c250c", [{"platform": "youtube"}, {"platform": "tiktok"}])
        self.assertEqual(len(kb["inline_keyboard"]), 2)
        for row in kb["inline_keyboard"]:
            for button in row:
                self.assertLessEqual(len(button["callback_data"].encode()), 64)
        self.assertEqual(telegram_buttons.parse(kb["inline_keyboard"][1][1]["callback_data"]),
                         ("t", "tiktok", "QSPPyA1736U@772j7c250c"))

    def test_plus_one_day_moves_only_that_platform(self):
        text, targets = telegram_buttons.apply("t", "tiktok", "v@12")
        self.assertIn("Thu 10 Dec, 19:00", text)
        tiktok = next(t for t in posting_calendar.load_calendar()[0]["targets"] if t["platform"] == "tiktok")
        self.assertEqual(tiktok["when"], "2026-12-10T19:00:00+07:00")

    def test_posted_on_every_platform_marks_the_clip_posted(self):
        from pipeline.export import read_sheet
        telegram_buttons.apply("p", "youtube", "v@12")
        self.assertEqual(read_sheet(Path(self.dir.name) / "clips.csv")[0]["status"], "ready")
        telegram_buttons.apply("s", "tiktok", "v@12")  # skipped counts as done
        _, targets = telegram_buttons.apply("p", "youtube", "v@12")
        row = read_sheet(Path(self.dir.name) / "clips.csv")[0]
        self.assertEqual(row["status"], "posted")
        self.assertTrue(row["posted_at"])
        rows = telegram_buttons.keyboard("v@12", targets)["inline_keyboard"]
        self.assertEqual([r[0]["text"] for r in rows], ["✅ YouTube posted", "❌ TikTok skipped"])

    def test_taps_from_another_chat_are_ignored(self):
        sent = []
        tap = {"callback_query": {"id": "1", "data": "cs1|p|y|v@12", "from": {"id": 999},
                                  "message": {"message_id": 5, "chat": {"id": 777}}}}
        with patch("pipeline.telegram_delivery.call", side_effect=lambda *a, **k: sent.append(a)):
            self.assertFalse(telegram_buttons.handle("t", "777", tap))
            self.assertEqual(sent, [])
            tap["callback_query"]["from"]["id"] = 777
            self.assertTrue(telegram_buttons.handle("t", "777", tap))
        self.assertEqual([a[1] for a in sent], ["answerCallbackQuery", "editMessageReplyMarkup"])

    def test_start_messages_are_kept_for_find_my_id(self):
        telegram_buttons.handle("tok", "1", {"message": {"chat": {"id": 42, "type": "private", "first_name": "M"}}})
        self.assertIn("42", telegram_buttons.SEEN["tok"])


class ChapterTests(unittest.TestCase):
    def test_chapters_start_at_zero_skip_short_parts_and_need_three(self):
        got = combine.chapter_lines(["A", "B", "Tiny", "C"], [40.0, 44.0, 6.0, 37.0], 0.5)
        self.assertEqual(got, ["0:00 A", "0:39 B", "1:28 C"])
        self.assertEqual(combine.chapter_lines(["A", "B"], [40.0, 44.0], 0.5), [])

    def test_description_gets_the_saved_chapters(self):
        with tempfile.TemporaryDirectory() as directory, patch("pipeline.common.WORK", Path(directory)):
            self.assertEqual(combine.with_chapters("v@1j1", "Desc"), "Desc")
            path = combine._chapters_file("v@1j1")
            path.parent.mkdir(parents=True)
            path.write_text("0:00 A\n0:39 B\n1:29 C\n", encoding="utf-8")
            self.assertEqual(combine.with_chapters("v@1j1", "Desc\n"), "Desc\n\nChapters\n0:00 A\n0:39 B\n1:29 C")


if __name__ == "__main__":
    unittest.main()
