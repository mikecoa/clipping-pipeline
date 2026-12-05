"""Moment scoring, sentence edges, job steps, calendar moves and covers; no live services."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from pipeline import app, covers, moments, posting_calendar, telegram_delivery

# "oke kita jalan." · pause · "eh polisi ngejar" · pause · "nyebur bro"
WORDS = [(10.0, "oke"), (10.3, "kita"), (10.6, "jalan."), (12.0, "eh"), (12.3, "polisi"),
         (12.6, "ngejar"), (14.5, "nyebur"), (14.8, "bro")]
LINES = [(10, 11, "oke kita jalan"), (12, 15, "eh polisi ngejar nyebur bro")]


class SentenceEdgeTests(unittest.TestCase):
    def test_pauses_and_full_stops_are_breaks(self):
        self.assertEqual(moments.breaks(WORDS)[1:3], [(11.2, 12.0), (13.2, 14.5)])

    def test_mid_sentence_edges_are_flagged_and_snapped_to_the_nearest_break(self):
        res = moments.check_edges(WORDS, 12.4, 14.9)  # starts inside "polisi", cuts "bro"
        self.assertEqual((res["start_ok"], res["end_ok"]), (False, False))
        self.assertEqual(res["snap_start"], 11.8)   # just before "eh"
        self.assertEqual(res["snap_end"], 15.6)     # just after "bro"
        fixed = moments.check_edges(WORDS, res["snap_start"], res["snap_end"])
        self.assertTrue(fixed["start_ok"] and fixed["end_ok"])

    def test_edges_in_a_pause_are_fine_and_far_from_words_unknown(self):
        self.assertEqual(moments.check_edges(WORDS, 11.5, 13.4), {"known": True, "start_ok": True, "end_ok": True})
        self.assertEqual(moments.check_edges(WORDS, 500, 600), {"known": False})


class ScoringTests(unittest.TestCase):
    def test_model_moments_are_checked_snapped_and_scored(self):
        raw = [{"start": "0:00:12.4", "end": "0:00:40", "title": "Polisi ngejar", "hook": 0.9,
                "complete": "0.8", "packed": 1.4, "reason": "big   fail"},
               {"start": "9:00:00", "end": "9:00:30"},     # outside this block
               {"start": "0:00:20", "end": "0:00:25"},     # too short to be a clip
               "nonsense"]
        got = moments.clean_moments(raw, (0, 480), WORDS, LINES)
        self.assertEqual(len(got), 1)
        m = got[0]
        self.assertEqual((m["start"], m["end"]), (11.8, 40.0))  # start moved back to before "eh"
        self.assertEqual(m["packed"], 1.0)  # clamped to 0-1
        self.assertEqual(m["score"], round(0.4 * 0.9 + 0.3 * 0.8 + 0.3 * 1.0, 2))
        self.assertEqual(m["reason"], "big fail")
        self.assertIn("polisi", m["quote"])

    def test_overlapping_moments_keep_the_better_one(self):
        a = {"start": 0, "end": 40, "score": 0.9}
        b = {"start": 5, "end": 45, "score": 0.6}
        c = {"start": 100, "end": 130, "score": 0.5}
        self.assertEqual(moments.dedupe([b, a, c]), [a, c])

    def test_blocks_overlap_and_cover_the_video(self):
        self.assertEqual(moments.blocks(1000), [(0.0, 480.0), (420.0, 900.0), (840.0, 1000)])
        self.assertEqual(moments.blocks(900), [(0.0, 480.0), (420.0, 900)])

    def test_a_scan_saves_each_block_and_a_second_scan_reuses_them(self):
        info = {"id": "vid12345678", "title": "GTA", "channel": "Windah", "duration": 900}
        lines = [(t, t + 2, f"line {t}") for t in range(0, 900, 30)]
        asked = []

        def model(transcript, *_):
            asked.append(transcript)
            first = int(transcript.split("]")[0].strip("[").split(":")[-1]) if transcript else 0
            return [{"start": f"0:{len(asked) * 3:02d}:00", "end": f"0:{len(asked) * 3:02d}:40",
                     "hook": 0.8, "complete": 0.8, "packed": 0.8, "title": f"Moment {first}"}]

        with tempfile.TemporaryDirectory() as directory, \
                patch.object(moments, "WORK", Path(directory)), \
                patch("pipeline.titles.captions", return_value=(info, lines)), \
                patch("pipeline.titles.caption_words", return_value=(info, [])), \
                patch.object(moments, "ask_model", side_effect=model):
            scorer = moments.Scorer()
            scorer.jobs["vid12345678"] = {"state": "running", "done": 0, "total": 0, "moments": [], "error": ""}
            scorer._run("https://youtu.be/vid12345678", "vid12345678", False)
            first = scorer.status("vid12345678")
            self.assertEqual((first["state"], first["done"], first["total"]), ("done", 2, 2))
            self.assertEqual(len(asked), 2)
            # a new page (no job in memory) sees the saved scores without asking the model again
            self.assertEqual(moments.Scorer().status("vid12345678")["state"], "saved")
            scorer._run("https://youtu.be/vid12345678", "vid12345678", False)
            self.assertEqual(len(asked), 2)


class JobStepTests(unittest.TestCase):
    LOG = ["$ x", "[fetch] peak 1: 1-2", "[fetch] peak 2: 3-4", "[clip] transcribing a",
           "[clip] #1: 1 -> 2", "ValueError: boom"]

    def test_a_failed_render_marks_that_step_and_earlier_ones_done(self):
        got = {s["key"]: s["state"] for s in app.steps(self.LOG, 2, "peaks", "failed", False)}
        self.assertEqual(got, {"download": "done", "voices": "skipped", "transcribe": "done",
                               "render": "failed", "save": "waiting"})

    def test_join_step_only_when_joining_and_no_steps_for_telegram(self):
        self.assertEqual(app.steps(self.LOG, 2, "peaks", "running", True)[-1]["key"], "join")
        self.assertEqual(app.steps(self.LOG, 2, "telegram", "running", False), [])

    def test_retry_runs_the_last_clipping_job_again(self):
        job = app.Job()
        with patch.object(app.subprocess, "Popen") as popen, patch.object(app.threading, "Thread"):
            popen.return_value.poll.return_value = 0
            job.start(["https://x", "--peaks", "2"], 2, "peaks", {"CAPTIONS": "1"})
            job.retry()
            self.assertEqual(popen.call_count, 2)
            self.assertEqual(popen.call_args_list[0].args, popen.call_args_list[1].args)
            job.start(["plan.json"], 1, "telegram", {}, module="pipeline.telegram_delivery")
            with self.assertRaises(ValueError):  # sending to Telegram twice is never a retry
                job.retry()


class CalendarMoveTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.patches = [patch.object(posting_calendar, "library_root", return_value=Path(self.dir.name)),
                        patch("pipeline.cloud_store.configured", return_value=False)]
        for p in self.patches:
            p.start()
        item = [{"id": "v@12", "title": "Clip", "when": "2026-12-09T19:00:00+07:00"}]
        posting_calendar.record_calendar(item, {"v@12": {"channel": "Windah"}}, {"v@12": [
            {"platform": "youtube", "account": "WC", "bot": "windah", "message": 41},
            {"platform": "tiktok", "account": "WC", "bot": "windah", "message": 41}]})

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.dir.cleanup()

    def test_moving_one_platform_keeps_the_other_and_the_bot_details(self):
        entry, old = posting_calendar.move_target("v@12", "tiktok", "WC", "2026-12-10T19:00:00+07:00")
        self.assertEqual(old, "2026-12-09T19:00:00+07:00")
        saved = posting_calendar.load_calendar()[0]
        tiktok = next(t for t in saved["targets"] if t["platform"] == "tiktok")
        youtube = next(t for t in saved["targets"] if t["platform"] == "youtube")
        self.assertEqual(tiktok, {"platform": "tiktok", "account": "WC", "bot": "windah", "message": 41,
                                  "when": "2026-12-10T19:00:00+07:00"})
        self.assertNotIn("when", youtube)
        # moved back to the reminder's own time: no separate time any more
        posting_calendar.move_target("v@12", "tiktok", "WC", "2026-12-09T19:00:00+07:00")
        self.assertNotIn("when", next(t for t in posting_calendar.load_calendar()[0]["targets"]
                                      if t["platform"] == "tiktok"))

    def test_removing_the_last_platform_removes_the_reminder(self):
        posting_calendar.remove_target("v@12", "youtube", "WC")
        self.assertEqual([t["platform"] for t in posting_calendar.load_calendar()[0]["targets"]], ["tiktok"])
        posting_calendar.remove_target("v@12", "tiktok", "WC")
        self.assertEqual(posting_calendar.load_calendar(), [])
        with self.assertRaises(ValueError):
            posting_calendar.move_target("v@12", "tiktok", "WC", "2026-12-10T19:00:00+07:00")

    def test_a_time_without_zone_is_refused(self):
        with self.assertRaises(ValueError):
            posting_calendar.move_target("v@12", "youtube", "WC", "2026-12-10T19:00:00")

    def test_the_bot_gets_a_reply_to_the_clips_video(self):
        sent = []
        with patch("pipeline.telegram_bots.routes", return_value={"windah": ("123:abc", "777")}), \
                patch.object(telegram_delivery, "call", side_effect=lambda t, m, d=None, f=None: sent.append((m, d))):
            ok = telegram_delivery.notify_change({"platform": "tiktok", "account": "WC", "bot": "windah", "message": 41},
                                                 "Clip <1>", "2026-12-09T19:00:00+07:00", "2026-12-10T19:00:00+07:00")
        self.assertTrue(ok)
        method, data = sent[0]
        self.assertEqual((method, data["chat_id"]), ("sendMessage", "777"))
        self.assertEqual(json.loads(data["reply_parameters"])["message_id"], 41)
        self.assertIn("Clip &lt;1&gt;", data["text"])
        self.assertIn("Thu 10 Dec 2026, 19:00", data["text"])
        self.assertNotIn("123:abc", data["text"])

    def test_no_bot_means_no_note(self):
        with patch("pipeline.telegram_bots.routes", return_value={}), \
                patch("pipeline.app.load_accounts", return_value={}), \
                patch("pipeline.app.load_social_accounts", return_value=[]):
            self.assertFalse(telegram_delivery.notify_change({"platform": "youtube", "account": "X"}, "Clip",
                                                             "2026-12-09T19:00:00+07:00"))


class CoverTests(unittest.TestCase):
    def test_loudest_moments_skip_the_title_and_stay_apart(self):
        rate = covers.RATE
        audio = np.full(rate * 12, 200, dtype=np.int16)
        audio[rate * 1: rate * 2] = 30000            # loud, but under the opening title
        audio[int(rate * 6): int(rate * 6.5)] = 20000  # the shout
        audio[int(rate * 7): int(rate * 7.5)] = 15000  # too close to the shout
        audio[int(rate * 9.5): rate * 10] = 9000
        fake = SimpleNamespace(stdout=audio.tobytes())
        with patch.object(covers.subprocess, "run", return_value=fake), \
                patch("pipeline.captions.find_ffmpeg", return_value="ffmpeg"):
            got = covers.loud_moments(Path("clip.mp4"), 2)
        self.assertEqual(got, [6.5, 10.0])

    def test_choosing_copies_the_candidate_and_clear_removes_it(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(covers, "WORK", Path(directory)):
            covers.folder().mkdir()
            covers.candidate("v@12", 1).write_bytes(b"jpg")
            self.assertIsNone(covers.chosen("v@12"))
            covers.choose("v@12", 1)
            self.assertEqual(covers.chosen("v@12").read_bytes(), b"jpg")
            covers.clear("v@12")
            self.assertIsNone(covers.chosen("v@12"))
            with self.assertRaises(ValueError):
                covers.choose("v@12", 2)


if __name__ == "__main__":
    unittest.main()
