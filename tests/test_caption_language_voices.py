"""Captions in a chosen language and a color per voice (no Ollama, no rendering)."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from pipeline import bilingual, captions, translate
from pipeline.captions import Word


class TranslateTests(unittest.TestCase):
    def test_sentences_break_on_punctuation_pauses_and_voice(self):
        words = [Word("Halo", 0, .3, voice="streamer"), Word("guys.", .3, .6, voice="streamer"),
                 Word("Ayo", .7, .9, voice="streamer"), Word("go", 2.0, 2.2, voice="streamer"),
                 Word("Move!", 2.3, 2.6, voice="SPEAKER_01")]
        self.assertEqual([[w.text for w in g] for g in translate.sentences(words)],
                         [["Halo", "guys."], ["Ayo"], ["go"], ["Move!"]])

    def test_japanese_lines_stay_whole_when_the_voice_flickers(self):
        chars = "ニコチやったエキサイトバイク"
        words = [Word(c, i * .1, (i + 1) * .1, voice="v:B" if 6 <= i < 9 else "p:p1") for i, c in enumerate(chars)]
        words.append(Word("!", 1.4, 1.5, voice="p:p1"))
        groups = translate.sentences(words)
        self.assertEqual(len(groups), 1)
        self.assertEqual({w.voice for w in groups[0]}, {"p:p1"})

    def test_a_line_repeated_by_speech_recognition_is_left_out(self):
        groups = [[Word("a", 0, 1)], [Word("b", 1, 2)], [Word("c", 2, 3)], [Word("d", 3, 4)]]
        _, lines = translate.drop_repeats(groups, ["もう終わった?", "あ、もう終わった?", "あ、もう終わった?", "恥ずかしい!"])
        self.assertEqual(lines, ["もう終わった?", "あ、もう終わった?", "恥ずかしい!"])

    def test_translated_words_keep_the_sentence_time_and_speaker(self):
        group = [Word("Akhirnya", 1.0, 1.5, voice="streamer"), Word("lunas!", 1.5, 2.0, voice="streamer")]
        out = translate.spread(group, "Finally paid off!")
        self.assertEqual([w.text for w in out], ["Finally", "paid", "off!"])
        self.assertEqual((out[0].start, out[-1].end), (1.0, 2.0))
        self.assertTrue(all(w.voice == "streamer" for w in out))

    def test_ollama_failure_keeps_the_spoken_words(self):
        words = [Word("Halo", 0, .3)]
        with tempfile.TemporaryDirectory() as d, patch.object(translate, "WORK", Path(d)), \
             patch.object(translate, "_ollama", side_effect=RuntimeError("Ollama isn't running")):
            self.assertIs(translate.translate_words(words, "en", log=lambda *_: None), words)

    def test_wrong_line_count_is_split_and_retried(self):
        words = [Word("こんにちは。", 0, .5), Word("さようなら。", 1, 1.5)]
        def reply(lines, lang, title, who, model):
            return [] if len(lines) == 2 else ["Hello." if lines[0].startswith("こん") else "Goodbye."]
        with tempfile.TemporaryDirectory() as d, patch.object(translate, "WORK", Path(d)), \
             patch.object(translate, "_ollama", side_effect=reply):
            out = translate.translate_words(words, "en", log=lambda *_: None)
            self.assertEqual([w.text for w in out], ["Hello.", "Goodbye."])
            self.assertEqual((out[0].start, out[1].start), (0, 1))

    def test_empty_or_japanese_line_is_retried_and_bad_cache_rejected(self):
        words = [Word("こんにちは。", 0, .5), Word("さようなら。", 1, 1.5)]
        calls = []
        def reply(lines, lang, title, who, model):
            calls.append(lines)
            return ["", "さようなら。"] if len(lines) == 2 else ["Hello." if lines[0].startswith("こん") else "Goodbye."]
        with tempfile.TemporaryDirectory() as d, patch.object(translate, "WORK", Path(d)), \
             patch.object(translate, "_ollama", side_effect=reply):
            self.assertEqual([w.text for w in translate.translate_words(words, "en", log=lambda *_: None)],
                             ["Hello.", "Goodbye."])
            cache = next((Path(d) / "_translate").glob("*.json"))
            cache.write_text('["", "さようなら。"]', encoding="utf-8")
            calls.clear()
            self.assertEqual([w.text for w in translate.translate_words(words, "en", log=lambda *_: None)],
                             ["Hello.", "Goodbye."])
            self.assertTrue(calls)

    def test_untranslatable_japanese_fails_without_caching(self):
        words = [Word("こんにちは。", 0, .5)]
        with tempfile.TemporaryDirectory() as d, patch.object(translate, "WORK", Path(d)), \
             patch.object(translate, "_ollama", return_value=[""]):
            with self.assertRaisesRegex(RuntimeError, "untranslated Japanese"):
                translate.translate_words(words, "en", log=lambda *_: None)
            self.assertEqual(list((Path(d) / "_translate").glob("*.json")), [])

    def test_same_as_spoken_does_nothing(self):
        words = [Word("Halo", 0, .3)]
        with patch.object(translate, "env", return_value="source"):
            self.assertEqual(translate.target(), "")
            self.assertIs(translate.translate_words(words, log=lambda *_: None), words)

    def test_translation_model_precedence_and_model_scoped_cache(self):
        values = {"OLLAMA_MODEL": "gemma4:12b", "TRANSLATE_MODEL": "gemma4:26b"}
        def setting(key, default=None):
            return values.get(key, default)
        reply = Mock(side_effect=lambda lines, lang, title, who, model: [model] * len(lines))
        words = [Word("こんにちは。", 0, 1)]
        with tempfile.TemporaryDirectory() as d, patch.object(translate, "WORK", Path(d)), \
             patch.object(translate, "env", side_effect=setting), patch.object(translate, "_ollama", reply):
            self.assertEqual(translate.translation_model(), "gemma4:26b")
            first = translate.translate_words(words, "en", log=lambda *_: None)
            self.assertEqual(first[0].text, "gemma4:26b")
            translate.translate_words(words, "en", log=lambda *_: None)
            self.assertEqual(reply.call_count, 1)
            values["TRANSLATE_MODEL"] = "qwen3.6:35b-a3b"
            second = translate.translate_words(words, "en", log=lambda *_: None)
            self.assertEqual(second[0].text, "qwen3.6:35b-a3b")
            self.assertEqual(reply.call_count, 2)
            self.assertEqual(len(list((Path(d) / "_translate").glob("*.json"))), 2)
            values["TRANSLATE_MODEL"] = ""
            self.assertEqual(translate.translation_model(), "gemma4:12b")
            values["OLLAMA_MODEL"] = ""
            self.assertEqual(translate.translation_model(), "gemma4:12b")


class VoiceColorTests(unittest.TestCase):
    def test_each_voice_gets_its_color_and_the_streamer_the_first(self):
        words = [Word("move", 0, .3, voice="SPEAKER_02"), Word("now", .3, .6, voice="SPEAKER_02"),
                 Word("okay", 1.0, 1.3, voice="streamer")]
        self.assertEqual(captions.voice_order(words), ["streamer", "SPEAKER_02"])
        with tempfile.TemporaryDirectory() as d, patch.dict("os.environ", {"CAPTION_VOICE_COLORS": "#112233,#AABBCC"}):
            text = captions.build_ass(words, Path(d) / "c.ass", "voices").read_text(encoding="utf-8")
        caps = [line for line in text.splitlines() if ",Cap," in line]
        self.assertTrue(any("\\c&H00332211&" in c or "\\c&H00332211}" in c for c in caps if "OKAY" in c))
        self.assertTrue(any("&H00CCBBAA" in c for c in caps if "MOVE" in c))
        self.assertFalse(any("MOVE" in c and "OKAY" in c for c in caps))  # never two voices in one group

    def test_bad_colors_fall_back_to_the_defaults(self):
        with patch.dict("os.environ", {"CAPTION_VOICE_COLORS": "red,#12"}):
            self.assertEqual(captions.voice_colors(), captions.VOICE_COLORS)


class JapaneseTests(unittest.TestCase):
    def test_long_vad_gap_is_retried_in_short_windows(self):
        original = [{"word": "late", "start": 17.67, "end": 18.0}]
        def recovered(whisper, audio, clips, lang, prompt, batch_size):
            a = clips[0]["start"]
            return [{"word": "early", "start": a + .2, "end": a + .5}]
        with patch.object(bilingual, "_words", side_effect=recovered) as call:
            out = bilingual._recover_gaps(None, None, [{"start": 0, "end": 18}], original, "ja", 16)
        self.assertEqual([w["start"] for w in out], [.2, 7.2, 14.2, 17.67])
        self.assertEqual(call.call_count, 3)

    def test_late_asr_utterance_snaps_to_detected_speech_onset(self):
        words = [Word("hello", 3.25, 3.65), Word("there", 3.65, 4.1),
                 Word("again", 5.0, 5.3)]
        aligned = captions.snap_to_speech(words, [(2.58, 3.15), (4.7, 5.4)])
        self.assertEqual([w.start for w in aligned], [2.58, 2.98, 4.7])
        self.assertEqual(words[0].start, 3.25)
        with tempfile.TemporaryDirectory() as d:
            ass = captions.build_ass(aligned, Path(d) / "c.ass").read_text(encoding="utf-8")
        self.assertIn("Dialogue: 0,0:00:02.58,", ass)

    def test_caption_lead_keeps_words_at_clip_edge(self):
        source = [Word("first", .03, .12), Word("second", .3, .5)]
        led = captions.lead_words(source, .15)
        self.assertEqual([(w.start, w.end) for w in led], [(0.0, .05), (.15, .35)])
        self.assertEqual(source[0].start, .03)

    def test_overlapping_new_voice_can_start_at_its_own_onset(self):
        words = [Word("look", 31.7, 33.01, voice="a"),
                 Word("hello", 33.27, 33.6, voice="b")]
        fixed = captions.snap_to_speech(captions.lead_words(words, .15),
                                         [(31.7, 33.01), (32.87, 33.7)])
        self.assertEqual(fixed[1].start, 32.87)

    def test_japanese_is_split_into_timed_characters(self):
        from types import SimpleNamespace
        text = "恥ずかしい!1位取ってないじゃない"  # one run-on "word", as WhisperX gives Japanese
        chars = [{"char": ch, "start_time": i * .2, "end_time": i * .2 + .2} for i, ch in enumerate(text)]
        t = SimpleNamespace(words=[SimpleNamespace(text=text, start_time=0, end_time=1.6)],
                            get_char_info=lambda: chars)
        words = captions.caption_words(t)
        self.assertEqual([w.text for w in words][:8], ["恥", "ず", "か", "し", "い!", "1", "位", "取"])
        self.assertEqual(captions.join_words([w.text for w in words]), text)
        self.assertEqual(captions.join_words(["Halo", "guys"]), "Halo guys")

    def test_japanese_groups_end_at_sentence_ends(self):
        words = [Word(ch, i * .2, i * .2 + .2) for i, ch in enumerate(["で", "す", "か!", "恥", "ず"])]
        groups = captions._chunks(words, 3, 18)
        self.assertEqual([[w.text for w in g] for g in groups], [["で", "す", "か!"], ["恥", "ず"]])


if __name__ == "__main__":
    unittest.main()
