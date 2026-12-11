"""Voice additions without YouTube, ffmpeg, or speaker models."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pipeline import voice_add, voices


class VoiceAddTests(unittest.TestCase):
    def test_times_and_url(self):
        for value, expected in [("1:23:45", 5025), ("83:45", 5025), ("5025", 5025),
                                ("1h2m3s", 3723)]:
            self.assertEqual(voice_add.parse_time(value), expected)
        for suffix, expected in [("&t=1h2m3s", 3723), ("&t=123", 123)]:
            self.assertEqual(voice_add.video_request("https://www.youtube.com/watch?v=abcdefghijk" + suffix)[1], expected)
        with self.assertRaises(ValueError):
            voice_add.video_request("https://www.youtube.com/watch?v=abcdefghijk", seconds=181)

    def test_speaker_selection_and_refusal(self):
        person = {"name": "A", "samples": [[1, 0]]}
        detection = {"talk": {"main": 30, "ours": 12}, "embeddings": {},
                     "turns": [[0, 20, "main", [0, 1]], [20, 32, "ours", [1, 0]]]}
        speaker, _, score, turns = voice_add.best_speaker(detection, person)
        self.assertEqual((speaker, score, turns), ("ours", 1.0, [[20.0, 32.0]]))
        self.assertEqual(voice_add.best_speaker(detection, {"name": "new", "samples": []})[0], "main")
        with self.assertRaisesRegex(ValueError, "No speaker matched"):
            voice_add.best_speaker({"talk": {"main": 20}, "turns": [[0, 20, "main", [0, 1]]]}, person)
        self.assertEqual(voice_add.best_speaker(
            {"talk": {"main": 20}, "turns": [[0, 20, "main", [0, 1]]]},
            person, use_main=True)[0], "main")

    def test_user_samples_survive_automatic_trimming_and_sources_stay_aligned(self):
        person = {"id": "p1", "name": "A", "samples": [], "sources": []}
        for i in range(voices.MAX_SAMPLES - 1):
            voices.learn(person, [1, 0], {"title": str(i)})
        voices.learn(person, [0, 1], {"title": "mine", "added_by": "user"})
        voices.learn(person, [1, 0], {"title": "new auto"})
        self.assertEqual(len(person["samples"]), voices.MAX_SAMPLES)
        self.assertEqual(person["sources"][-2]["title"], "mine")
        self.assertEqual(person["sources"][-1]["title"], "new auto")
        self.assertEqual(person["samples"][-2], [0, 1])
        with self.assertRaisesRegex(ValueError, "Remove one"):
            voices.learn(person, [0, 1], {"added_by": "user"})
        voices.remove_sample(person, 0)
        voices.learn(person, [0, 1], {"title": "second", "added_by": "user"})
        self.assertEqual(len(person["samples"]), len(person["sources"]))
        self.assertEqual(person["sources"][-1]["title"], "second")

    def test_trim_keeps_user_excerpt_with_its_source(self):
        with tempfile.TemporaryDirectory() as root, patch.object(voices, "voices_dir", return_value=Path(root)):
            folder = Path(root) / "samples" / "p1"
            folder.mkdir(parents=True)
            auto_name, user_name = "a" * 32 + ".m4a", "b" * 32 + ".m4a"
            (folder / auto_name).write_bytes(b"automatic")
            (folder / user_name).write_bytes(b"manual")
            person = {"id": "p1", "name": "A", "samples": [], "sources": []}
            voices.learn(person, [1, 0], {"title": "old", "audio": auto_name})
            for i in range(voices.MAX_SAMPLES - 2):
                voices.learn(person, [1, 0], {"title": str(i)})
            voices.learn(person, [0, 1], {"title": "mine", "audio": user_name, "added_by": "user"})
            voices.learn(person, [1, 0], {"title": "new"})
            self.assertFalse((folder / auto_name).exists())
            self.assertTrue((folder / user_name).exists())
            i = next(i for i, s in enumerate(person["sources"]) if isinstance(s, dict) and s.get("title") == "mine")
            self.assertEqual(person["samples"][i], [0, 1])
            self.assertEqual(voices.sample_audio_file(person, i), folder / user_name)

    def test_token_expiry_removes_preview(self):
        temp = tempfile.TemporaryDirectory()
        try:
            voice_add._previews["expired"] = {"person": "p1", "temp": temp, "expires": 10}
            voice_add.expire(11)
            self.assertNotIn("expired", voice_add._previews)
            with self.assertRaisesRegex(ValueError, "expired"):
                voice_add.preview_audio("expired", "p1")
            self.assertFalse(Path(temp.name).exists())
        finally:
            temp.cleanup()

    def test_more_appends_only_unsampled_channel_videos(self):
        person = {"id": "p1", "name": "A", "color": "#FFD700", "handle": "@AChannel", "samples": [[1, 0]],
                  "sources": [None], "sampled_from": ["already"]}
        library = {"people": [person], "skipped": {}}
        listing = {"entries": [{"id": "already", "title": "old", "duration": 500},
                               {"id": "fresh", "title": "new", "duration": 500}]}
        detection = {"talk": {"A": 20}, "turns": [[0, 20, "A", [1, 0]]], "embeddings": {}}
        with tempfile.TemporaryDirectory() as root:
            audio = Path(root) / "audio.m4a"
            audio.write_bytes(b"fake")
            with patch.object(voices, "load_library", return_value=library), \
                 patch.object(voices, "save_library") as save, \
                 patch("pipeline.enroll._channel", return_value=listing), \
                 patch("pipeline.enroll._audio", return_value=audio) as download, \
                 patch("pipeline.speakers.diarize_file", return_value=detection), \
                 patch.object(voices, "save_snippet", side_effect=lambda p, s, *a: s):
                result = voice_add.more("p1")
        self.assertEqual(len(result["added"]), 1)
        self.assertEqual(download.call_args.args[0], "fresh")
        self.assertEqual(person["sampled_from"], ["already", "fresh"])
        self.assertEqual(person["sources"][-1]["video_id"], "fresh")
        self.assertEqual(len(person["samples"]), len(person["sources"]))
        save.assert_called_once()


if __name__ == "__main__":
    unittest.main()
