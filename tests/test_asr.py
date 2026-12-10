"""Choosing the transcription model, and keeping each model's transcript; no models are loaded."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from pipeline import asr, clip


class EngineTests(unittest.TestCase):
    def test_unknown_engine_falls_back_to_whisper(self):
        with patch("pipeline.asr.env", return_value="nope"):
            self.assertEqual(asr.engine(), "whisper")
        with patch("pipeline.asr.env", return_value="Cohere"):
            self.assertEqual(asr.engine(), "cohere")

    def test_language_support(self):
        self.assertTrue(asr.supports("whisper", "id"))
        self.assertTrue(asr.supports("cohere", "en"))
        self.assertFalse(asr.supports("cohere", "id"))
        self.assertTrue(asr.supports("cohere", None))  # nothing to check

    def test_pieces_cut_at_quiet_points_and_cover_everything(self):
        sr = asr.SR
        audio = np.full(75 * sr, 0.3, dtype=np.float32)
        audio[int(24.5 * sr): int(25.5 * sr)] = 0  # a pause at 25 s
        pieces = asr._pieces(audio)
        self.assertEqual(pieces[0][0], 0)
        self.assertEqual(pieces[-1][1], len(audio))
        self.assertTrue(all(a[1] == b[0] for a, b in zip(pieces, pieces[1:])))
        self.assertTrue(all(e - s <= asr.PIECE * sr for s, e in pieces))
        self.assertTrue(24.5 <= pieces[0][1] / sr <= 25.5)

    def test_words_become_a_transcription_with_sentences(self):
        t = asr.to_transcription([{"word": "Go", "start": 1.0, "end": 1.2}, {"word": "now.", "start": 1.3, "end": 1.6},
                                  {"word": "Okay.", "start": 3.0, "end": 3.4}], None, "test")
        self.assertEqual(t.text, "Go now. Okay.")
        self.assertEqual([round(s["start_time"], 1) for s in t.get_sentence_info()], [1.0, 3.0])


class TranscriptCacheTests(unittest.TestCase):
    def test_switching_models_keeps_both_transcripts(self):
        whisper = asr.to_transcription([{"word": "halo.", "start": 0.0, "end": 0.5}], "id", "w")
        cohere = asr.to_transcription([{"word": "hello.", "start": 0.0, "end": 0.5}], "id", "c")
        with tempfile.TemporaryDirectory() as d:
            cache = Path(d) / "transcript.json"
            clip._save_transcript(cache, "large-v3", whisper)
            self.assertIsNone(clip._saved_transcript(cache, "cohere-transcribe-2.0 lang=id"))
            clip._save_transcript(cache, "cohere-transcribe-2.0 lang=id", cohere)
            self.assertEqual(clip._saved_transcript(cache, "large-v3").text, "halo.")  # back to Whisper: no redo
            self.assertEqual(clip._saved_transcript(cache, "cohere-transcribe-2.0 lang=id").text, "hello.")
            self.assertIsNone(clip._saved_transcript(cache, "large-v3-turbo"))  # other settings: redo

    def test_an_old_whisper_transcript_is_kept_before_cohere_replaces_it(self):
        old = asr.to_transcription([{"word": "lama.", "start": 0.0, "end": 0.5}], "id", "w")
        with tempfile.TemporaryDirectory() as d:
            cache = Path(d) / "transcript.json"
            old.store_as_json_file(str(cache))
            cache.with_suffix(".model").write_text("large-v3")  # made before this change: no copy yet
            clip._saved_transcript(cache, "cohere-transcribe-2.0 lang=id")
            self.assertTrue((Path(d) / "transcript.whisper.json").exists())


if __name__ == "__main__":
    unittest.main()
