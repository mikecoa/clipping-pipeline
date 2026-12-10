"""Test the TTS subprocess protocol without a model or GPU."""

import io
import json
from pathlib import Path
import subprocess
import unittest
from unittest.mock import MagicMock, patch

from pipeline.vidgen import tts


class TtsTests(unittest.TestCase):
    def setUp(self):
        ready = patch.object(tts, "available", return_value=(True, ""))
        self.addCleanup(ready.stop)
        ready.start()

    def worker(self, stdout="", stderr="", exit_code=0):
        process = MagicMock()
        process.stdout = io.StringIO(stdout)
        process.stderr = io.StringIO(stderr)
        process.wait.return_value = exit_code
        process.poll.return_value = exit_code
        launch = patch.object(tts.subprocess, "Popen", return_value=process)
        self.addCleanup(launch.stop)
        return launch.start(), process

    def test_batch_job_and_results(self):
        first = Path("audio") / "first.wav"
        second = Path("audio") / "second.wav"
        reference = Path("audio") / "speaker.wav"
        rows = [
            {"out": str(first), "seconds": 1.25},
            {"out": str(second), "seconds": 2},
        ]
        launch, process = self.worker(
            stdout="\n".join(map(json.dumps, rows)),
            stderr="Loading model\nFinished\n",
        )
        log = MagicMock()
        interpreter = str(Path("other") / "python.exe")
        with patch.dict("os.environ", {"VIDGEN_TTS_PYTHON": interpreter}):
            self.assertEqual(tts.synthesize_many([
                {"text": "Selamat pagí", "voice": "(A calm narrator)", "out": first, "seed": 42},
                {"text": "Apa kabar?", "voice": reference, "out": second},
            ], language="id", log=log), [1.25, 2.0])
        launch.assert_called_once_with(
            [interpreter, "-u", "-X", "utf8", str(tts.WORKER)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            encoding="utf-8", errors="replace",
        )
        job = json.loads(process.stdin.write.call_args.args[0])
        self.assertEqual(job, {
            "language": "id",
            "items": [
                {"text": "Selamat pagí", "voice": "(A calm narrator)", "out": str(first), "seed": 42},
                {"text": "Apa kabar?", "voice": str(reference), "out": str(second), "seed": 0},
            ],
        })
        process.stdin.close.assert_called_once()
        self.assertEqual([message.args[0] for message in log.call_args_list],
                         ["[tts] Loading model", "[tts] Finished"])

    def test_worker_failure_includes_diagnostic(self):
        self.worker(stderr="TTS error: CUDA out of memory\n", exit_code=1)
        with self.assertRaisesRegex(RuntimeError, "CUDA out of memory"):
            tts.synthesize_many([{"text": "Halo", "out": "line.wav"}], log=lambda _: None)

    def test_results_must_match_the_requested_files(self):
        self.worker(stdout='{"out":"other.wav","seconds":1}')
        with self.assertRaisesRegex(RuntimeError, "unexpected output path"):
            tts.synthesize_many([{"text": "Halo", "out": "line.wav"}])

    def test_single_item_defaults(self):
        _, process = self.worker(stdout='{"out":"line.wav","seconds":1}')
        self.assertEqual(tts.synthesize("Halo", "", "line.wav"), 1.0)
        self.assertEqual(json.loads(process.stdin.write.call_args.args[0]), {
            "language": "id",
            "items": [{"text": "Halo", "voice": "", "out": "line.wav", "seed": 0}],
        })

    def test_empty_batch_does_not_launch_a_worker(self):
        launch, _ = self.worker()
        self.assertEqual(tts.synthesize_many([]), [])
        launch.assert_not_called()


if __name__ == "__main__":
    unittest.main()
