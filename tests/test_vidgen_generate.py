import json
import sys
import tempfile
import time
import unittest
import wave
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch

from pipeline.vidgen import comfy, generate, graphs, project


class GraphTests(unittest.TestCase):
    def test_workflows_match_saved_comfy_node_schemas(self):
        report = comfy.COMFY_DIR.parent / "report"
        if not (report / "KSampler.json").is_file():
            self.skipTest(f"Local ComfyUI schema report unavailable at {report}")
        workflows = {
            "flux2": graphs.image("flux2", "cartoon", "", 768, 1344, 1),
            "flux2 edit": graphs.image("flux2", "cartoon", "", 768, 1344, 1,
                                       refs=["a.png", "b.png", "c.png"]),
            "zimage": graphs.image("zimage", "realistic", "", 1024, 1024, 1),
            **{
                f"wan {fmt}": graphs.video("still.png", "waves", "flicker", *size, 121, 2)
                for fmt, size in graphs.VIDEO_SIZES.items()
            },
        }
        for label, graph in workflows.items():
            with self.subTest(workflow=label):
                schemas = {
                    node["class_type"]: json.loads(
                        (report / f"{node['class_type']}.json").read_text(encoding="utf-8-sig")
                    )[node["class_type"]]
                    for node in graph.values()
                }
                self.assertEqual(sum(schemas[node["class_type"]]["output_node"] for node in graph.values()), 1)
                for node in graph.values():
                    schema = schemas[node["class_type"]]["input"]
                    required, optional = schema.get("required", {}), schema.get("optional", {})
                    self.assertLessEqual(required.keys(), node["inputs"].keys(), node["class_type"])
                    for name, value in node["inputs"].items():
                        self.assertIn(name, required | optional, node["class_type"])
                        if isinstance(value, list):
                            source, slot = value
                            self.assertIn(source, graph)
                            outputs = schemas[graph[source]["class_type"]]["output"]
                            self.assertIn(slot, range(len(outputs)))
                            self.assertEqual(outputs[slot], (required | optional)[name][0])

    def test_flux_reference_limit_and_order(self):
        graph = graphs.image("flux2", "cartoon", "", 768, 1344, 1, refs=list("abcd"))
        references = [(node_id, node["inputs"]) for node_id, node in graph.items()
                      if node["class_type"] == "ReferenceLatent"]
        self.assertEqual(len(references), 3)
        for (previous, _), (_, next_inputs) in zip(references, references[1:]):
            self.assertEqual(next_inputs["conditioning"], [previous, 0])
        guider = next(node for node in graph.values() if node["class_type"] == "CFGGuider")
        self.assertEqual(guider["inputs"]["positive"], [references[-1][0], 0])

    def test_zimage_ignores_references_and_wan_rejects_invalid_length(self):
        with self.assertLogs(graphs.__name__, level="INFO"):
            graph = graphs.image("zimage", "realistic", "", 1024, 1024, 1, refs=["ref.png"])
        self.assertFalse(any(node["class_type"] == "LoadImage" for node in graph.values()))
        with self.assertRaisesRegex(ValueError, "4k"):
            graphs.video("still.png", "waves", "", 704, 1280, 120)


class ComfyTests(unittest.TestCase):
    def test_history_reproduces_node_error(self):
        payload = {"status": {"status_str": "error", "messages": [
            ["execution_error", {"node_type": "KSampler", "exception_message": "Out of memory"}],
        ]}}
        with self.assertRaisesRegex(RuntimeError, "KSampler.*Out of memory"):
            comfy._outputs(payload, Path("."))

    def test_run_polls_and_downloads_images_and_videos(self):
        history = {"job-id": {"status": {"status_str": "success"}, "outputs": {
            "1": {"images": [{"filename": "still.png", "subfolder": "vidgen"}]},
            "2": {"video": [{"filename": "shot.mp4"}], "text": ["ignored"]},
            "3": {"gifs": [{"filename": "motion.gif", "type": "temp"}]},
        }}}
        replies = [{"prompt_id": "job-id"}, {}, {"queue_running": [[0, "job-id"]]}, history]
        with tempfile.TemporaryDirectory() as directory, patch.object(comfy, "_json", side_effect=replies) as request, \
                patch.object(comfy.time, "sleep"), patch.object(comfy, "_download") as download:
            download.side_effect = lambda item, out: out / item["filename"]
            files = comfy.run({}, directory, log=Mock())
        self.assertEqual([file.name for file in files], ["still.png", "shot.mp4", "motion.gif"])
        self.assertTrue(request.call_args_list[0].args[1]["client_id"])


class RunnerTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        root = patch.object(project, "ROOT", Path(work.name))
        root.start()
        self.addCleanup(root.stop)
        self.runner = generate.Runner()
        self.data = project.create("Cartoon", "flat-cartoon", "vertical", "id")
        self.pid = self.data["id"]
        self.directory = project.folder(self.pid)

    def wait(self):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            status = self.runner.status()
            if status["state"] != "running":
                return status
            time.sleep(0.01)
        self.fail("VidGen worker failed to finish")

    def test_busy_stop_and_per_item_persistence(self):
        for _ in range(2):
            project.add_scene(self.data)
        project.save(self.data)
        entered, release = Event(), Event()

        def image(graph, out, log):
            entered.set()
            release.wait(5)
            for i in range(45):
                log(f"message {i}")
            output = out / "image.png"
            output.write_bytes(b"image")
            return [output]

        with patch.object(comfy, "ensure_running"), patch.object(comfy, "run", side_effect=image) as run:
            self.assertEqual(self.runner.status(self.pid)["state"], "idle")
            self.runner.start(self.pid, "images")
            try:
                self.assertTrue(entered.wait(2))
                self.assertEqual(self.runner.status(self.pid)["state"], "running")
                self.assertEqual(self.runner.status("unrelated")["state"], "idle")
                with self.assertRaisesRegex(ValueError, "already running"):
                    self.runner.start(self.pid, "images")
                self.runner.stop()
            finally:
                release.set()
            status = self.wait()
        self.assertEqual((status["state"], status["done"], status["total"]), ("stopped", 1, 2))
        self.assertEqual(len(status["log"]), 40)
        self.assertEqual(status["log"][-1], "[vidgen] images (1 of 2)")
        self.assertEqual(run.call_count, 1)
        self.assertEqual([scene["image"] for scene in project.load(self.pid)["scenes"]],
                         ["scenes/s1.png", None])

    def test_failed_job_can_retry_and_script_keeps_project_id(self):
        project.add_scene(self.data)
        project.save(self.data)
        with patch.object(comfy, "ensure_running"), patch.object(comfy, "run", side_effect=RuntimeError("broken")):
            self.runner.start(self.pid, "images")
            status = self.wait()
        self.assertEqual((status["state"], status["error"]), ("failed", "broken"))
        self.assertIsNone(project.load(self.pid)["scenes"][0]["image"])
        with patch.object(comfy, "free_memory"), patch.object(generate.script, "_ask", return_value={
            "title": "New story", "scenes": [{"image_prompt": "Wide shot of a car"}],
        }):
            self.runner.start(self.pid, "script", {"topic": "New story", "style": "realistic",
                                                  "language": "en", "scenes": 1, "format": "square"})
            self.assertEqual(self.wait()["state"], "done")
        saved = project.load(self.pid)
        self.assertEqual((saved["id"], saved["title"], saved["language"], saved["format"]),
                         (self.pid, "New story", "en", "square"))
        self.assertEqual(list(project.ROOT.iterdir()), [self.directory])

    def test_all_builds_assets_in_order_and_resumes(self):
        scene_words = [{"word": "Halo", "start": 0.0, "end": 0.2}]
        project.add_character(self.data, name="Dudung", look="green shirt", voice="(Cheerful man)")
        project.add_scene(self.data, kind="motion", characters=["c1"], lines=[
            {"speaker": "narrator", "text": "Halo."}, {"speaker": "c1", "text": "Pagi!"},
        ])
        project.save(self.data)
        stages = []

        def run(graph, out, log):
            classes = [node["class_type"] for node in graph.values()]
            kind = "video" if "SaveVideo" in classes else "image" if "ReferenceLatent" in classes else "character"
            stages.append(kind)
            path = out / ("output.mp4" if kind == "video" else "output.png")
            path.write_bytes(b"media")
            return [path]

        def synthesize(items, language, log):
            stages.append("voice")
            self.assertEqual(language, "id")
            self.assertEqual([item["voice"] for item in items], [project.NARRATOR_VOICE, "(Cheerful man)"])
            for item in items:
                with wave.open(str(item["out"]), "wb") as wav:
                    wav.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
                    wav.writeframes(b"\xff\x7f" * 4000)
            return [0.5, 0.5]

        def render(directory, log):
            stages.append("render")
            saved = project.load(self.pid)
            self.assertEqual(saved["scenes"][0]["words"], scene_words)
            saved["output"] = "final.mp4"
            result = directory / saved["output"]
            result.write_bytes(b"render")
            project.save(saved)
            return result

        whisper = Mock()
        whisper.return_value.transcribe.return_value = (
            [SimpleNamespace(words=[SimpleNamespace(word=" Halo ", start=0.0, end=0.2)])], None,
        )
        with patch.object(comfy, "ensure_running"), patch.object(comfy, "run", side_effect=run), \
                patch.object(comfy, "upload_image", side_effect=lambda path: path.name) as upload, \
                patch.object(comfy, "free_memory") as free, \
                patch.object(generate.tts, "synthesize_many", side_effect=synthesize), \
                patch.object(generate.render, "render", side_effect=render), \
                patch.dict(sys.modules, faster_whisper=SimpleNamespace(WhisperModel=whisper)):
            self.runner.start(self.pid, "all")
            status = self.wait()
            self.assertEqual(status["state"], "done", status["error"])
            self.runner.start(self.pid, "all")
            self.assertEqual(self.wait()["state"], "done")
        self.assertEqual(stages, ["character", "image", "video", "voice", "render"])
        self.assertEqual([call.args[0].name for call in upload.call_args_list], ["c1.png", "s1.png"])
        free.assert_called_once()
        whisper.assert_called_once_with("large-v3", device="cuda", compute_type="float16")
        self.assertEqual(whisper.return_value.transcribe.call_args.kwargs,
                         {"language": "id", "initial_prompt": "Halo. Pagi!", "word_timestamps": True})
        scene = project.load(self.pid)["scenes"][0]
        with wave.open(str(self.directory / scene["audio"]), "rb") as wav:
            self.assertEqual(wav.getnframes(), 10000)
            wav.setpos(4000)
            self.assertEqual(wav.readframes(2000), b"\0" * 4000)
        self.assertAlmostEqual(scene["duration"], 1.6)


if __name__ == "__main__":
    unittest.main()
