import json
import tempfile
import threading
import unittest
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import urlencode

from pipeline import app
from pipeline.vidgen import project


class VidGenApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        cls.addClassCleanup(cls.server.server_close)
        worker = threading.Thread(target=cls.server.serve_forever, daemon=True)
        worker.start()
        cls.addClassCleanup(worker.join, 2)
        cls.addClassCleanup(cls.server.shutdown)

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.enterContext(patch.object(project, "ROOT", Path(temporary.name) / "_vidgen"))
        self.enterContext(patch.object(app, "VIDGEN_JOBS", None))
        status, payload, _ = self.request("new", {"title": "Test story", "style": "flat-cartoon"})
        self.assertEqual(status, 201)
        self.pid = payload["project"]["id"]

    def request(self, route, data=None, headers=None, query=None):
        path = f"/api/vidgen/{route}"
        if query:
            path += "?" + urlencode(query)
        conn = HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        request_headers = dict(headers or {})
        try:
            if data is None:
                conn.request("GET", path, headers=request_headers)
            else:
                request_headers["Content-Type"] = "application/json"
                conn.request("POST", path, json.dumps(data), request_headers)
            response = conn.getresponse()
            body = response.read()
            if (response.getheader("Content-Type") or "").startswith("application/json"):
                body = json.loads(body)
            return response.status, body, dict(response.getheaders())
        finally:
            conn.close()

    def test_invalid_ids(self):
        for invalid in ("../bad", "20261210-090000-ABCD", "20261210-090000-abcd/extra", ""):
            for route in ("project", "file", "status"):
                with self.subTest(route=route, invalid=invalid):
                    self.assertEqual(self.request(route, query={"id": invalid})[0], 400)
            self.assertEqual(self.request("delete", {"id": invalid})[0], 400)
            self.assertEqual(self.request("save", {"project": {"id": invalid}})[0], 400)
            self.assertEqual(self.request("run", {"id": invalid, "action": "all"})[0], 400)

    def test_media_paths_and_ranges(self):
        directory = project.folder(self.pid)
        (directory.parent / "outside.mp4").write_bytes(b"outside")
        (directory / "final.mp4").write_bytes(b"0123456789")
        for path in ("../outside.mp4", "..\\outside.mp4", "sub/../final.mp4", "/final.mp4", "C:final.mp4"):
            with self.subTest(path=path):
                self.assertEqual(self.request("file", query={"id": self.pid, "path": path})[0], 400)
        self.assertEqual(self.request("file", query={"id": self.pid, "path": "project.json"})[0], 404)
        query = {"id": self.pid, "path": "final.mp4"}
        status, body, headers = self.request("file", headers={"Range": "bytes=2-5"}, query=query)
        self.assertEqual((status, body), (206, b"2345"))
        self.assertEqual(headers["Content-Range"], "bytes 2-5/10")
        self.assertEqual(headers["Content-Type"], "video/mp4")
        self.assertEqual(self.request("file", headers={"Range": "bytes=99-"}, query=query)[0], 416)

    def test_save_filters_noneditable_fields(self):
        data = project.load(self.pid)
        char = project.add_character(data, image="chars/c1.png")
        scene = project.add_scene(data, image="scenes/s1.png", video="scenes/s1.mp4", audio="audio/s1.wav",
                                  duration=6.0, words=[{"word": "Hello", "start": 0, "end": 1}])
        data["output"] = "final.mp4"
        project.save(data)
        edited = {"id": self.pid, "title": "Edited title", "output": "forged.mp4", "_next_s_id": 999,
                  "narrator": {"voice": "Soft", "audio": "fake.wav"},
                  "characters": [{"id": char["id"], "name": "Editor", "image": "forged.png"}],
                  "scenes": [{"id": "s2", "kind": "still", "camera": "none", "image": "forged.png"},
                             {"id": scene["id"], "banner": "A NEW BANNER", "duration": 99, "words": [],
                              "image": "forged.png", "video": None, "audio": None,
                              "lines": [{"speaker": "narrator", "text": "Hello", "audio": "forged.wav"}]}]}
        self.assertEqual(self.request("save", {"project": edited})[0], 200)
        saved = project.load(self.pid)
        self.assertEqual(saved["title"], "Edited title")
        self.assertEqual(saved["output"], "final.mp4")
        self.assertEqual(saved["_next_s_id"], 3)
        self.assertEqual(saved["narrator"], {"voice": "Soft"})
        self.assertEqual(saved["characters"][0]["image"], char["image"])
        new_scene, saved_scene = saved["scenes"]
        self.assertEqual(new_scene["id"], "s2")
        self.assertIsNone(new_scene.get("image"))
        self.assertEqual(saved_scene["lines"], [{"speaker": "narrator", "text": "Hello"}])
        for field in ("image", "video", "audio", "duration", "words"):
            self.assertEqual(saved_scene[field], scene[field])

    def test_failed_save_leaves_project_unchanged(self):
        status, _, _ = self.request("save", {"project": {"id": self.pid, "scenes": [
            {"id": "s1", "kind": "motion", "camera": "none", "characters": ["c9"]},
        ]}})
        self.assertEqual(status, 400)
        self.assertEqual(project.load(self.pid)["scenes"], [])

    def test_cross_origin_mutation_is_rejected(self):
        result = self.request("delete", {"id": self.pid}, headers={"Origin": "https://example.com"})
        self.assertEqual(result[0], 403)
        self.assertEqual(project.load(self.pid)["title"], "Test story")

    def test_run_validates_script_and_scene_targets(self):
        jobs = Mock()
        jobs.status.return_value = {"state": "idle"}
        with patch.object(app, "VIDGEN_JOBS", jobs):
            body = {"id": self.pid, "action": "script"}
            invalid = {"topic": "A story", "scenes": 13}
            self.assertEqual(self.request("run", {**body, "target": invalid})[0], 400)
            self.assertEqual(self.request("run", {**body, "action": "images", "target": "s1"})[0], 400)
            jobs.start.assert_not_called()
            self.assertEqual(self.request("run", {**body, "target": {"topic": "A story", "scenes": 4}})[0], 202)
            jobs.start.assert_called_once_with(self.pid, "script", {"topic": "A story", "scenes": 4,
                                                                    "style": "flat-cartoon", "language": "id",
                                                                    "format": "vertical"})

    def test_clipping_and_vidgen_jobs_exclude_each_other(self):
        jobs = Mock()
        jobs.status.return_value = {"state": "running", "pid": self.pid}
        with patch.object(app, "VIDGEN_JOBS", jobs):
            with self.assertRaisesRegex(ValueError, "VidGen is running"):
                app.Job().start([], 1, "clip", {})
            self.assertEqual(self.request("save", {"project": {"id": self.pid, "title": "Busy"}})[0], 409)
            jobs.status.return_value = {"state": "idle"}
            with patch.object(app, "JOB", Mock(running=True)):
                self.assertEqual(self.request("run", {"id": self.pid, "action": "render"})[0], 409)
            jobs.start.assert_not_called()
