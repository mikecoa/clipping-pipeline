"""Saved edits: one auto entry per video, bulk delete, duplicates (no network)."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pipeline import app


def edit(vid, start="1:00", end="1:30"):
    return {"url": f"https://www.youtube.com/watch?v={vid}", "ranges": [{"start": start, "end": end}]}


class SavedEditTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        root = Path(self.dir.name)
        self.patches = [patch("pipeline.app.library_root", return_value=root),
                        patch("pipeline.cloud_store.configured", return_value=False)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.dir.cleanup()

    def test_clips_made_again_from_a_video_keep_one_auto_entry(self):
        with patch("pipeline.app.time.time", side_effect=[1, 1, 2, 2, 3, 3]):
            app.save_edit("Mine", edit("aaaaaaaaaaa"))
            app.save_edit("Used", edit("aaaaaaaaaaa"), auto=True)
            app.save_edit("Used", edit("aaaaaaaaaaa", "2:00", "2:30"), auto=True)
        edits = app.load_edits()
        self.assertEqual([e["auto"] for e in edits], [True, False])
        self.assertEqual(edits[0]["edit"]["ranges"][0]["start"], "2:00")

    def test_delete_many_and_reject_bad_ids(self):
        ids = []
        for i, vid in enumerate(["aaaaaaaaaaa", "bbbbbbbbbbb", "ccccccccccc"]):
            with patch("pipeline.app.time.time", return_value=10 + i):
                ids.append(app.save_edit(vid, edit(vid))["id"])
        self.assertEqual(app.delete_edits(ids[:2] + ["999"]), 2)
        self.assertEqual([e["id"] for e in app.load_edits()], [ids[2]])
        for bad in ("x", ["../a"], [1], None):
            with self.assertRaises(ValueError):
                app.delete_edits(bad)

    def test_same_video_and_ranges_share_a_signature(self):
        a = edit("aaaaaaaaaaa")
        b = {**edit("aaaaaaaaaaa"), "url": "https://youtu.be/aaaaaaaaaaa?t=5", "title": "other"}
        self.assertEqual(app.edit_signature(a), app.edit_signature(b))
        self.assertNotEqual(app.edit_signature(a), app.edit_signature(edit("aaaaaaaaaaa", "1:00", "1:31")))


if __name__ == "__main__":
    unittest.main()
