"""Named voices: library, matching, corrections, sampling, caption rows (no models, no rendering)."""
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import urlopen
from http.server import ThreadingHTTPServer

from pipeline import enroll, voices
from pipeline.app import Handler
from pipeline.captions import Word, build_voice_rows, smooth_voices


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

    def test_old_per_channel_voices_become_one_library(self):
        (self.root / "voices").mkdir()
        (self.root / "voices" / "Miko.json").write_text(json.dumps({"embedding": [1, 0, 0]}), encoding="utf-8")
        (self.root / "voices" / "Miko.people.json").write_text(json.dumps({"people": [
            {"id": "p1", "name": "Suisei", "color": "#4FC3F7", "samples": [[0, 1, 0]]}]}), encoding="utf-8")
        people = voices.load_people()
        self.assertEqual([p["name"] for p in people], ["Suisei", "Miko"])
        self.assertEqual(voices.find_person(people, channel="Miko")["name"], "Miko")
        self.assertGreater(voices.score([1, 0, 0], people[1]), .99)
        voices.save_people(people + [voices.new_person([], "Marine")])
        self.assertEqual(len(voices.load_people()), 3)

    def test_a_person_matches_one_voice_per_clip(self):
        people = [{"id": "p1", "name": "Miko", "color": "#FFD700", "samples": [emb(1, 0, 0)]}]
        found = {"v:A": {"embedding": emb(.9, .1, 0)}, "v:B": {"embedding": emb(.7, .7, 0)}}
        self.assertEqual(voices.auto_matches(found, people), {"v:A": "p1"})  # B is close too, but A is closer

    def test_unknown_voices_are_white_and_the_videos_people_come_first(self):
        people = [{"id": "p1", "name": "Miko", "color": "#FFD700", "samples": [emb(1, 0, 0)]},
                  {"id": "p2", "name": "Suisei", "color": "#4FC3F7", "samples": [emb(0, 1, 0)]},
                  {"id": "p3", "name": "Sound-alike", "color": "#FF6B9A", "samples": [emb(.99, .14, 0)]}]
        data = {"words": [{"voice": "v:A"}, {"voice": "v:B"}, {"voice": "v:C"}],
                "voices": {"v:A": {"embedding": emb(.99, .14, 0)}, "v:B": {"embedding": emb(0, 0, 1)},
                           "v:C": {"embedding": emb(0, 1, 0)}},
                "overrides": {"v:C": "hide"}, "people": ["p1", "p2"]}
        out = {v["key"]: v for v in voices.resolve(data, people)}
        self.assertEqual((out["v:A"]["name"], out["v:A"]["color"]), ("Miko", "#FFD700"))  # in the video
        self.assertEqual((out["v:B"]["name"], out["v:B"]["color"]), ("Unknown voice 1", "#FFFFFF"))
        self.assertTrue(out["v:C"]["hidden"])
        # recognized turn by turn when the clip was made: that person, and nobody else is
        data = {"words": [{"voice": "p:p2"}, {"voice": "v:A"}], "people": ["p1", "p2"],
                "voices": {"p:p2": {"embedding": emb(0, 1, 0)}, "v:A": {"embedding": emb(0, 1, 0)}}}
        out = {v["key"]: v for v in voices.resolve(data, people)}
        self.assertEqual(out["p:p2"]["name"], "Suisei")
        self.assertIsNone(out["v:A"]["person"])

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
        self.assertEqual(voices.load_people()[0]["samples"], [[0.0, 0.0, 1.0]])
        with self.assertRaises(ValueError):
            voices.assign(final, "v:Z", "hide")

    def test_samples_from_their_own_videos_are_kept(self):
        person = {"samples": [emb(1, 0)], "core_samples": 1}
        for i in range(voices.MAX_SAMPLES + 5):
            voices.learn(person, emb(0, 1))
        self.assertEqual(len(person["samples"]), voices.MAX_SAMPLES)
        self.assertEqual(person["samples"][0], [1.0, 0.0])

    def test_sources_follow_trimming_and_removal_deletes_audio(self):
        person = {"id": "p1", "samples": [emb(1, 0)], "core_samples": 1}  # old library has no sources
        for i in range(voices.MAX_SAMPLES + 2):
            voices.learn(person, emb(0, 1), {"title": f"sample {i}"})
        self.assertEqual(len(person["sources"]), voices.MAX_SAMPLES)
        self.assertIsNone(person["sources"][0])
        self.assertEqual([s["title"] for s in person["sources"][1:]], [f"sample {i}" for i in range(3, voices.MAX_SAMPLES + 2)])
        audio = self.root / "voices" / "samples" / "p1" / ("a" * 32 + ".m4a")
        audio.parent.mkdir(parents=True)
        audio.write_bytes(b"sample")
        person["sources"][2]["audio"] = audio.name
        voices.remove_sample(person, 2)
        self.assertFalse(audio.exists())
        self.assertEqual(person["sources"][1]["title"], "sample 3")
        self.assertEqual(person["core_samples"], 1)

    def test_audio_api_rejects_invalid_person_and_index_paths(self):
        person = voices.new_person([], "Test")
        voices.learn(person, emb(1, 0), {"audio": "b" * 32 + ".m4a"})
        voices.save_people([person])
        audio = self.root / "voices" / "samples" / person["id"] / ("b" * 32 + ".m4a")
        audio.parent.mkdir(parents=True)
        audio.write_bytes(b"sample audio")
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_port}/api/voices/sample-audio"
        try:
            with urlopen(f"{base}?id=p1&n=0") as response:
                self.assertEqual(response.read(), b"sample audio")
            for query in ("id=..%2Fp1&n=0", "id=p1&n=..%2F0", "id=p1&n=-1", "id=p1&n=1"):
                with self.assertRaises(HTTPError) as error:
                    urlopen(f"{base}?{query}")
                self.assertEqual(error.exception.code, 404)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_summary_keeps_each_voices_longest_stretch(self):
        words = [Word("a", 0, .5, voice="v:A"), Word("b", .5, 1.0, voice="v:A"),
                 Word("c", 1.2, 1.5, voice="v:B"), Word("d", 5.0, 5.2, voice="v:A")]
        out = voices.summarize(words, {"v:A": [1, 0], "v:B": [0, 1]})
        self.assertEqual(out["v:A"]["sample"], [0, 1.0])
        self.assertEqual(out["v:A"]["seconds"], 1.2)
        self.assertEqual(out["v:B"]["embedding"], [0, 1])


class SamplingTests(unittest.TestCase):
    def test_tagged_streamers_but_not_social_or_agency_accounts(self):
        desc = ("@HoshimachiSuisei ＠ホロメン\nwith https://www.youtube.com/@MarineHoushou !\n"
                "▽ X @sakuramiko35\nhttps://www.tiktok.com/@sakuramiko_hololive\n"
                "▶ホロライブ公式YouTube @hololive\nmail me@example.com\n@SakuraMiko")
        self.assertEqual(enroll.tagged_handles(desc, own="@SakuraMiko"), ["@HoshimachiSuisei", "@MarineHoushou"])

    def test_the_voice_in_most_of_their_videos_is_theirs(self):
        miko, guest, game = emb(1, 0, 0), emb(0, 1, 0), emb(0, 0, 1)

        def solo(v, share=1.0):
            return {"embeddings": {"A": v, "B": guest}, "talk": {"A": 40 * share, "B": 40 * (1 - share)},
                    "turns": [[0, 5, "A", v]]}
        portions = [("v1", solo(miko)), ("v1", solo(miko, .5)),  # a conversation: left out
                    ("v2", solo(game)), ("v2", solo(miko)), ("v3", solo(miko))]
        prints, how = enroll.recurring_voice(portions, .55)
        self.assertEqual(len(prints), 3)
        self.assertIn("3 of 3", how)
        # nobody recurs (an agency channel with different people each time): no voice
        self.assertIsNone(enroll.recurring_voice([("v1", solo(miko)), ("v2", solo(game))], .55))


class CaptionRowTests(unittest.TestCase):
    def test_a_stray_word_takes_the_voice_around_it(self):
        words = [Word("chobike", 0, .5, voice="p:p1"), Word("i", .5, .6, voice="v:B"),
                 Word("got", .6, 1, voice="p:p1"), Word("yes", 1, 1.2, voice="v:B"), Word("ok", 1.2, 1.4, voice="v:B"),
                 Word("sure", 1.4, 2.2, voice="v:B")]
        self.assertEqual([w.voice for w in smooth_voices(words)], ["p:p1"] * 3 + ["v:B"] * 3)

    def test_each_voice_keeps_its_own_row(self):
        words = [Word("hello", 0, .5, voice="v:A"), Word("there", .5, 1, voice="v:A"),
                 Word("hi", .8, 1.1, voice="v:B"), Word("again", 1.2, 1.5, voice="v:A")]
        with tempfile.TemporaryDirectory() as d:
            ass = Path(d) / "c.ass"
            rows = build_voice_rows(words, ass, {"v:A": "#FFD700", "v:B": "#4FC3F7"})
            text = ass.read_text(encoding="utf-8")
        by = {r["voice"]: r for r in rows}
        self.assertLess(by["v:B"]["y"], by["v:A"]["y"])  # A talks most: the bottom row
        self.assertEqual(by["v:A"]["x"], by["v:B"]["x"])
        self.assertEqual(by["v:B"]["shown"], [[0.8, 1.9]])  # B stays up while A goes on
        self.assertIn("&H00F7C34F", text)


if __name__ == "__main__":
    unittest.main()
