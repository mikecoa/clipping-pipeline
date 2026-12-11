"""Clip formats (layouts): frame sizes, captions placement, ffmpeg graphs and clip ids; no rendering."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pipeline import captions
from pipeline.export import clip_id_for, moment_start


class LayoutTests(unittest.TestCase):
    def test_every_layout_has_a_frame_and_a_graph(self):
        for name, (_, w, h) in captions.LAYOUTS.items():
            f = captions.frame(name)
            self.assertEqual((f["w"], f["h"]), (w, h))
            self.assertTrue(0 < f["title_y"] < h and 0 < f["margin_v"] < h, name)
            graph = captions.layout_filter(name, "1500,740,420,280")
            self.assertTrue(graph.endswith("[v]"), name)
        self.assertIn("1920:1080", captions.layout_filter("landscape"))
        self.assertIn("1080:1080", captions.layout_filter("square"))

    def test_facecam_on_top_stacks_the_cam_first(self):
        self.assertTrue(captions.layout_filter("split-top").endswith("[cb][gt]vstack=inputs=2[v]"))
        self.assertTrue(captions.layout_filter("split").endswith("[gt][cb]vstack=inputs=2[v]"))

    def test_captions_and_titles_are_drawn_in_the_layouts_frame(self):
        words = [captions.Word("halo", 0.0, 0.4), captions.Word("guys", 0.5, 0.9)]
        with tempfile.TemporaryDirectory() as d:
            text = captions.build_ass(words, Path(d) / "a.ass", title="Judul", layout="landscape").read_text(
                encoding="utf-8")
        self.assertIn("PlayResX: 1920", text)
        self.assertIn("PlayResY: 1080", text)
        self.assertIn("\\pos(960,", text)  # the title is centred on the wide frame

    def test_a_clips_shape_picks_its_cover_frame(self):
        self.assertEqual(captions.frame_of_size(1920, 1080), "landscape")
        self.assertEqual(captions.frame_of_size(1080, 1080), "square")
        self.assertEqual(captions.frame_of_size(1080, 1920), "split")


class ClipIdTests(unittest.TestCase):
    def test_other_formats_are_separate_clips_of_the_same_moment(self):
        self.assertEqual(clip_id_for("abc", 772.9), "abc@772")
        self.assertEqual(clip_id_for("abc", 772.9, "landscape"), "abc@772-landscape")
        self.assertEqual(moment_start("abc@772-split-top"), 772)
        self.assertEqual(moment_start("abc@772"), 772)
        self.assertIsNone(moment_start("abc@358j1a2b3c"))  # a joined video


class TitleDesignTests(unittest.TestCase):
    def test_new_designs_generate_bounded_ass_in_both_shapes(self):
        designs = ("meme", "marker", "duotone", "news", "comic", "glow")
        titles = ("Misi Buka Kulkas Demi Protein Shake",
                  "Pencarian panjang sekali yang perlu dibungkus dengan rapi pada layar kecil",
                  "冷蔵庫を開けてプロテインシェイクを作るとても長いミッション")
        for layout in ("split", "landscape"):
            for design in designs:
                with patch.dict("os.environ", {"TITLE_DESIGN": design, "TITLE_BACKGROUND": "dark"}):
                    for title in titles:
                        with self.subTest(layout=layout, design=design, title=title):
                            ass = captions.title_dialogue(title, layout=layout)
                            events = ass.splitlines()
                            text_events = [line for line in events if line.startswith(("Dialogue: 4,", "Dialogue: 5,"))
                                           and "\\p1" not in line and not line.endswith("BREAKING")]
                            self.assertTrue(1 <= len(text_events) <= 3)
                            self.assertTrue(all(line.startswith("Dialogue: ") for line in events))
                            self.assertTrue(all("0:00:00.00,0:00:03.00" in line for line in events))
                            self.assertTrue(all("\\pos(" in line for line in events))
                            self.assertFalse(any("nan" in line.lower() for line in events))


if __name__ == "__main__":
    unittest.main()
