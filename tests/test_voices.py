"""Named voices: library, matching, corrections (no models, no rendering)."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pipeline import voices
from pipeline.captions import Word


def emb(*xs):
    return list(xs)


class VoiceLibraryTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.root = Path(self.dir.name)
        self.patch = patch("pipeline.export.library_root", return_value=self.root)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.dir.cleanup()

    def test_the_streamers_voice_print_becomes_the_first_person(self):
        (self.root / "voices").mkdir()
        (self.root / "voices" / "Miko.json").write_text(json.dumps({"embedding": [1, 0, 0]}), encoding="utf-8")
        people = voices.load_people("Miko")
        self.assertEqual([(p["name"], p["streamer"]) for p in people], [("Streamer", True)])
        voices.save_people("Miko", people + [voices.new_person([], "Suisei")])
        self.assertEqual([p["name"] for p in voices.load_people("Miko")], ["Streamer", "Suisei"])

    def test_a_person_matches_one_voice_per_clip(self):
        people = [{"id": "p1", "name": "Miko", "color": "#FFD700", "samples": [emb(1, 0, 0)]}]
        found = {"v:A": {"embedding": emb(.9, .1, 0)}, "v:B": {"embedding": emb(.7, .7, 0)}}
        self.assertEqual(voices.auto_matches(found, people), {"v:A": "p1"})  # B is close too, but A is closer

    def test_overrides_hide_and_colors(self):
        people = [{"id": "p1", "name": "Miko", "color": "#FFD700", "samples": [emb(1, 0, 0)]},
                  {"id": "p2", "name": "Suisei", "color": "#4FC3F7", "samples": [emb(0, 1, 0)]}]
        data = {"words": [{"voice": "v:A"}, {"voice": "v:B"}, {"voice": "v:C"}],
                "voices": {"v:A": {"embedding": emb(1, 0, 0)}, "v:B": {"embedding": emb(0, 0, 1)},
                           "v:C": {"embedding": emb(0, 1, 0)}},
                "overrides": {"v:C": "hide"}}
        out = {v["key"]: v for v in voices.resolve(data, people)}
        self.assertEqual((out["v:A"]["name"], out["v:A"]["color"]), ("Miko", "#FFD700"))
        self.assertEqual(out["v:B"]["name"], "Unknown voice 1")
        self.assertNotIn(out["v:B"]["color"], ("#FFD700", "#4FC3F7"))  # unknown voices skip people's colors
        self.assertTrue(out["v:C"]["hidden"])

    def test_naming_a_voice_teaches_the_person_and_reburns(self):
        final = self.root / "clip_00_final.mp4"
        data = {"channel": "Miko", "layout": "split", "title": "", "overrides": {},
                "words": [{"text": "halo", "start": 0, "end": .4, "voice": "v:A"}],
                "voices": {"v:A": {"seconds": .4, "sample": [0, .4], "embedding": emb(0, 0, 1)}}}
        voices.data_file(final).write_text(json.dumps(data), encoding="utf-8")
        with patch.object(voices, "burn") as burn:
            info = voices.assign(final, "v:A", {"name": "Suisei"})
        burn.assert_called_once()
        self.assertEqual(info["voices"][0]["name"], "Suisei")
        self.assertEqual(voices.load_people("Miko")[0]["samples"], [[0.0, 0.0, 1.0]])
        with self.assertRaises(ValueError):
            voices.assign(final, "v:Z", "hide")

    def test_summary_keeps_each_voices_longest_stretch(self):
        words = [Word("a", 0, .5, voice="v:A"), Word("b", .5, 1.0, voice="v:A"),
                 Word("c", 1.2, 1.5, voice="v:B"), Word("d", 5.0, 5.2, voice="v:A")]
        out = voices.summarize(words, {"v:A": [1, 0], "v:B": [0, 1]})
        self.assertEqual(out["v:A"]["sample"], [0, 1.0])
        self.assertEqual(out["v:A"]["seconds"], 1.2)
        self.assertEqual(out["v:B"]["embedding"], [0, 1])


if __name__ == "__main__":
    unittest.main()
