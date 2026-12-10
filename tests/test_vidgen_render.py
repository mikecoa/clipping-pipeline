"""Timeline, cache and FFmpeg integration tests for VidGen."""

import importlib
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

vidgen = importlib.import_module("pipeline.vidgen.render")


class VidGenTimelineTests(unittest.TestCase):
    def test_scene_duration_includes_pause_and_minimum(self):
        self.assertEqual(vidgen._scene_frames(None), 90)
        self.assertEqual(vidgen._scene_frames(0.4), 45)
        self.assertEqual(vidgen._scene_frames(1.65), 60)
        self.assertEqual(vidgen._scene_frames(2.0), 71)

    def test_words_follow_the_scene_start_for_fades_and_cuts(self):
        lengths = [60, 45, 90]
        words = [{"word": "Halo", "start": 0.2, "end": 0.5}]
        for overlap, expected in [(0, [0, 60, 105]), (vidgen.FADE_FRAMES, [0, 52, 89])]:
            starts = vidgen._scene_starts(lengths, overlap)
            self.assertEqual(starts, expected)
            word, = vidgen._scene_words(words, starts[-1])
            self.assertEqual(word.text, "Halo")
            self.assertAlmostEqual(word.start, expected[-1] / 30 + 0.2)
            self.assertAlmostEqual(word.end, expected[-1] / 30 + 0.5)
        self.assertEqual(words[0]["start"], 0.2)

    def test_cache_key_changes_with_render_inputs(self):
        with tempfile.TemporaryDirectory() as folder:
            image = Path(folder) / "scene.png"
            image.write_bytes(b"image")
            original = (image, False, 45, "none", "vertical")
            key = vidgen._cache_key(*original)
            self.assertEqual(vidgen._cache_key(*original), key)
            for index, changed in [(1, True), (2, 46), (3, "zoom-in"), (4, "square")]:
                params = list(original)
                params[index] = changed
                self.assertNotEqual(vidgen._cache_key(*params), key)
            stat = image.stat()
            os.utime(image, ns=(stat.st_atime_ns, stat.st_mtime_ns + 2_000_000_000))
            self.assertNotEqual(vidgen._cache_key(*original), key)


class VidGenFFmpegTests(unittest.TestCase):
    def test_render_two_scenes_with_fade_music_and_captions(self):
        try:
            ffmpeg = vidgen.captions.find_ffmpeg()
        except SystemExit as error:
            self.skipTest(str(error))
        ffprobe = shutil.which("ffprobe")
        if ffprobe is None:
            self.skipTest("ffprobe is unavailable")
        with tempfile.TemporaryDirectory(prefix="VidGen render ") as folder:
            project = Path(folder) / "test project"
            project.mkdir()
            library = Path(folder) / "isolated library"

            def generate(source, *args):
                subprocess.run([ffmpeg, "-y", "-v", "error", "-f", "lavfi", "-i", source, *args],
                               check=True, cwd=project, capture_output=True)

            generate("testsrc2=s=160x120", "-frames:v", "1", "still.png")
            generate("color=blue:s=160x120:r=15", "-t", "0.5", "shot.mp4")
            generate("sine=frequency=440:duration=1", "voice.wav")
            generate("sine=frequency=220:duration=0.7", "music.wav")
            project_file = project / "project.json"
            project_file.write_text(json.dumps({
                "title": "Sample: render", "format": "square",
                "music": {"path": "music.wav"},
                "scenes": [
                    {"kind": "still", "image": "still.png", "audio": "voice.wav", "camera": "pan-left",
                     "banner": "A scene", "words": [{"word": "Halo", "start": 0.1, "end": 0.9}]},
                    {"kind": "motion", "video": "shot.mp4", "audio": "voice.wav",
                     "words": [{"word": "Dunia", "start": 0.1, "end": 0.9}]},
                ],
            }), encoding="utf-8")

            logs = []
            with patch.dict(os.environ, {"CLIPPING_DIR": str(library)}), patch.object(
                vidgen.captions, "encoder_args",
                return_value=["-c:v", "libx264", "-preset", "ultrafast", "-threads:v", "2"],
            ):
                output = vidgen.render(project, log=logs.append)
            self.assertEqual(output.parent, library / "VidGen")
            self.assertTrue(output.name.endswith(" Sample render.mp4"))
            self.assertEqual((project / "final.mp4").read_bytes(), output.read_bytes())
            self.assertEqual(json.loads(project_file.read_text(encoding="utf-8"))["output"], "final.mp4")
            self.assertIn("[vidgen] scene 2 of 2", logs)
            self.assertEqual(len(list((project / "build").glob("scene-*.mp4"))), 2)

            info = json.loads(subprocess.check_output([ffprobe, "-v", "error", "-show_streams",
                                                       "-of", "json", str(output)]))
            video, audio = info["streams"]
            expected = (90 - vidgen.FADE_FRAMES) / 30
            self.assertEqual((video["width"], video["height"], video["r_frame_rate"]), (1080, 1080, "30/1"))
            self.assertAlmostEqual(float(video["duration"]), expected, delta=1 / 30)
            self.assertEqual((audio["codec_name"], audio["channels"]), ("aac", 2))
            self.assertAlmostEqual(float(audio["duration"]), expected, delta=1 / 30)
