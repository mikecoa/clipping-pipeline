import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pipeline.vidgen import project, script, styles


class VidGenTestCase(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(temp) / "_vidgen"
        self.enterContext(patch.object(project, "ROOT", self.root))


class ProjectTests(VidGenTestCase):
    def setUp(self):
        super().setUp()
        self.data = project.create("Mobil baru", "flat-cartoon", "vertical", "id")

    def test_project_round_trip_listing_and_delete(self):
        pid = self.data["id"]
        self.assertFalse(project.folder(pid).exists())
        self.assertEqual(self.data["narrator"]["voice"], "(A warm, clear adult narrator)")
        self.assertEqual(project.list_projects(), [])

        project.add_scene(self.data)
        project.add_scene(self.data, image="scenes/s2.png")
        self.data["output"] = "final.mp4"
        project.save(self.data)
        directory = project.folder(pid)
        (directory / "scenes").mkdir()
        (directory / "scenes" / "s2.png").touch()
        (directory / "final.mp4").touch()
        os.utime(directory / "project.json", (1000, 1000))
        newer = project.create("Newer", "anime", "landscape", "en")
        project.save(newer)
        self.root.joinpath("unrelated").mkdir()
        broken = self.root / "20261210-153000-cafe"
        broken.mkdir()
        (broken / "project.json").write_text("partial {", encoding="utf-8")

        self.assertEqual(project.load(pid), self.data)
        summaries = project.list_projects()
        self.assertEqual([row["id"] for row in summaries], [newer["id"], pid])
        self.assertEqual(summaries[1], {"id": pid, "title": "Mobil baru", "style": "flat-cartoon",
                                        "format": "vertical", "scenes": 2, "updated": 1000,
                                        "has_output": True, "thumb": "scenes/s2.png"})
        project.delete(pid)
        self.assertFalse(directory.exists())
        with self.assertRaises(FileNotFoundError):
            project.load(pid)

    def test_scene_and_character_edits_preserve_id_high_water_marks(self):
        c1 = project.add_character(self.data, name="Dudung")
        c2 = project.add_character(self.data, name="Tetangga")
        self.assertEqual((c1["id"], c2["id"]), ("c1", "c2"))
        self.assertEqual(project.update_character(self.data, "c2", {"look": "Tall man"})["look"], "Tall man")
        s1 = project.add_scene(self.data, characters=["c1", "c2"],
                               lines=[{"speaker": "c2", "text": "Boleh pinjam?"}])
        s2 = project.add_scene(self.data)
        self.assertEqual((s1["id"], s2["id"], s1["kind"]), ("s1", "s2", "still"))
        project.move_scene(self.data, "s2", 0)
        self.assertEqual([s["id"] for s in self.data["scenes"]], ["s2", "s1"])
        self.assertEqual(project.update_scene(self.data, "s1", camera="zoom-in")["camera"], "zoom-in")
        project.remove_scene(self.data, "s2")
        project.remove_character(self.data, "c2")
        self.assertEqual(self.data["scenes"][0]["characters"], ["c1"])
        self.assertEqual(self.data["scenes"][0]["lines"][0]["speaker"], "narrator")

        project.save(self.data)
        loaded = project.load(self.data["id"])
        self.assertEqual(project.add_character(loaded)["id"], "c3")
        self.assertEqual(project.add_scene(loaded)["id"], "s3")

    def test_id_validation_and_bad_edits_leave_project_intact(self):
        self.assertRegex(self.data["id"], r"^[0-9]{8}-[0-9]{6}-[a-f0-9]{4}$")
        project.save(self.data)
        self.assertNotEqual(project.new_id(), self.data["id"])
        for pid in ("../other", "..\\other", str(self.root), "20261210-153000-cafe/../other"):
            with self.subTest(pid=pid), self.assertRaises(ValueError):
                project.folder(pid)
        for fields in ({"style": "unknown"}, {"format": "wide"}, {"language": "id-ID"}, {"title": ""}):
            args = {"title": "Test", "style": "anime", "format": "vertical", "language": "id"}
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                project.create(**(args | fields))
        for fields in ({"kind": "invalid"}, {"camera": "tilt"}, {"banner": "x" * 81},
                       {"audio": "..\\outside.wav"}, {"image": "C:outside.png"}, {"characters": ["c7"]}):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                project.add_scene(self.data, **fields)
        self.assertEqual(self.data["scenes"], [])
        self.assertEqual(project.add_scene(self.data)["id"], "s1")

    def test_failed_replace_keeps_previous_manifest(self):
        project.save(self.data)
        original = self.data["title"]
        self.data["title"] = "Replacement"
        with patch.object(Path, "replace", side_effect=OSError("replace failed")), self.assertRaises(OSError):
            project.save(self.data)
        self.assertEqual(project.load(self.data["id"])["title"], original)
        self.assertEqual(list(project.folder(self.data["id"]).glob("*.tmp")), [])


class StyleTests(unittest.TestCase):
    def test_preset_order_and_prompts(self):
        self.assertEqual(list(styles.STYLES), ["realistic", "semi-realistic", "pixar-3d", "anime",
                                               "roblox", "flat-cartoon", "stickman"])
        for name, preset in styles.STYLES.items():
            with self.subTest(style=name):
                prompt = styles.image_prompt(name, "Wide shot of Dudung", ["Dudung wears a green shirt", ""])
                self.assertTrue(prompt.startswith(preset["prefix"]))
                self.assertEqual(prompt.splitlines()[-2], preset["suffix"])
                self.assertTrue(prompt.endswith(
                    "A clean full-frame image: no text, no captions, no user interface, "
                    "no player controls, no logo, no watermark."
                ))
                self.assertIn("Wide shot of Dudung", prompt)
                self.assertIn("Dudung wears a green shirt", prompt)
                self.assertIn(preset["motion_hint"], styles.video_prompt(name, "Dudung waves"))
                self.assertEqual(preset["image_model"], "zimage" if name == "realistic" else "flux2")


class ScriptTests(VidGenTestCase):
    def test_ollama_json_repair_and_optional_save(self):
        raw = {"title": "", "characters": [None, {"name": "Dudung", "voice": "cheerful man"},
                                           {"name": " dudung "}],
               "scenes": [None, {"characters": [" dudung ", "unknown", "c1"], "camera": "ZOOM IN",
                                 "kind": "motion", "banner": "mobil baru", "lines": [None, "Akhirnya!",
                                 {"speaker": "DUDUNG", "text": "Sudah lunas."},
                                 {"speaker": "unknown", "text": "Ada tetangga."}]},
                          {"image_prompt": "Second scene"}]}
        payload = {"message": {"content": "```json\n" + json.dumps(raw) + "\n```"}}
        with patch.object(script, "env", side_effect=lambda name, default: default), patch.object(
            script.urllib.request, "urlopen", return_value=io.BytesIO(json.dumps(payload).encode())
        ) as urlopen:
            data = script.write("Mobil Dudung", "flat-cartoon", scenes=0, save=True)
        request = urlopen.call_args.args[0]
        body = json.loads(request.data)
        self.assertEqual(request.full_url, "http://127.0.0.1:11434/api/chat")
        self.assertEqual((body["model"], body["format"], body["keep_alive"]), ("gemma4:12b", "json", 0))
        self.assertEqual(urlopen.call_args.kwargs["timeout"], 120)
        self.assertEqual(data["title"], "Mobil Dudung")
        self.assertEqual(len(data["characters"]), 1)
        self.assertEqual(data["characters"][0]["voice"], "(cheerful man)")
        self.assertEqual(len(data["scenes"]), 1)
        scene = data["scenes"][0]
        self.assertIn("Dudung", scene["image_prompt"])
        self.assertEqual((scene["characters"], scene["camera"], scene["kind"], scene["banner"]),
                         (["c1"], "zoom-in", "still", "MOBIL BARU"))
        self.assertEqual([line["speaker"] for line in scene["lines"]], ["narrator", "c1", "narrator"])
        self.assertEqual(project.load(data["id"]), data)

    def test_cast_uses_names_in_the_image_prompt(self):
        raw = {"characters": [{"name": "Dudung"}, {"name": "Istri Dudung"}],
               "scenes": [{"image_prompt": "Close-up of Istri Dudung waving.", "characters": ["c1"]}]}
        with patch.object(script, "_ask", return_value=raw):
            data = script.write("Mobil Dudung", "flat-cartoon")
        self.assertEqual(data["scenes"][0]["characters"], ["c2"])

    def test_rewrite_updates_only_requested_scene_in_memory(self):
        data = project.create("Test", "anime", "vertical", "id")
        project.add_character(data, name="Dudung")
        project.add_scene(data, banner="MOBIL BARU", characters=["c1"])
        original = project.add_scene(data, image_prompt="An empty garage")
        with patch.object(script, "_ask", return_value={"image_prompt": "Dudung smiles", "lines": [
            {"speaker": "Dudung", "text": "Tenang saja."}]}):
            scene = script.rewrite_scene(data, "s1", "Buat lebih singkat")
        self.assertEqual(scene["image_prompt"], "Dudung smiles")
        self.assertEqual(scene["lines"], [{"speaker": "c1", "text": "Tenang saja."}])
        self.assertEqual(scene["banner"], "MOBIL BARU")
        self.assertEqual(data["scenes"], [scene, original])
        self.assertFalse(project.folder(data["id"]).exists())


if __name__ == "__main__":
    unittest.main()
