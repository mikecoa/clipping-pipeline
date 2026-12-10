"""Background jobs for the local VidGen project pipeline."""

import sys
import wave
from collections import deque
from copy import deepcopy
from pathlib import Path
from secrets import randbits
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread

from . import comfy, graphs, project, render, script, styles, tts


_ALL = ("characters", "images", "videos", "voices", "render")
_TARGETS = {"characters": "characters", "images": "scenes", "videos": "scenes", "voices": "scenes"}


class _Stopped(Exception):
    pass


def _idle(pid=None):
    return {"pid": pid, "action": None, "target": None, "state": "idle", "step": "",
            "done": 0, "total": 0, "error": None}


def _asset(directory, value):
    if not value:
        return None
    path = (directory / value.replace("\\", "/")).resolve()
    return path if path.is_relative_to(directory.resolve()) and path.is_file() else None


def _place(directory, pending, relative):
    destination = directory / relative
    if not destination.parent.resolve().is_relative_to(directory.resolve()):
        raise ValueError("VidGen asset folder is outside the project.")
    destination.parent.mkdir(parents=True, exist_ok=True)
    pending.replace(destination)


def _join_wavs(paths, destination):
    """Join VoxCPM PCM WAVs with a quarter second between lines."""
    with wave.open(str(destination), "wb") as output:
        format_info = None
        for path in paths:
            with wave.open(str(path), "rb") as source:
                params = source.getnchannels(), source.getsampwidth(), source.getframerate()
                if format_info is None:
                    format_info = params
                    output.setnchannels(params[0])
                    output.setsampwidth(params[1])
                    output.setframerate(params[2])
                elif params == format_info:
                    channels, sample_bytes, rate = params
                    output.writeframes(b"\x00" * (round(rate * 0.25) * channels * sample_bytes))
                else:
                    raise RuntimeError("VoxCPM returned incompatible audio formats for this scene.")
                output.writeframes(source.readframes(source.getnframes()))
    with wave.open(str(destination), "rb") as combined:
        return combined.getnframes() / combined.getframerate()


def _voice(directory, speaker):
    voice = speaker.get("voice") or project.NARRATOR_VOICE
    reference = _asset(directory, voice) if voice.lower().endswith(".wav") else None
    return str(reference) if reference else voice


def _spoken_lines(scene):
    return [line for line in scene.get("lines", []) if line["text"].strip()]


def _voice_needed(directory, scene):
    if not _spoken_lines(scene):
        return bool(scene.get("audio") or scene.get("words") or scene.get("duration") != 3.0)
    return not _asset(directory, scene.get("audio")) or "words" not in scene or "duration" not in scene


def _new_whisper():
    if sys.platform == "win32":
        import torch  # noqa: F401  # Load the cuBLAS and cuDNN DLLs for CTranslate2.
    from faster_whisper import WhisperModel

    return WhisperModel("large-v3", device="cuda", compute_type="float16")


class Runner:
    """Serialize jobs and expose their progress to the app."""

    def __init__(self):
        self._lock = Lock()
        self._stop = Event()
        self._lines = deque(maxlen=40)
        self._job = _idle()

    def start(self, pid, action, target=None):
        with self._lock:
            if self._job["state"] == "running":
                raise ValueError("VidGen is already running a job.")
            if action not in (*_ALL, "all", "script"):
                raise ValueError(f"Unknown VidGen action: {action}.")
            project.folder(pid)
            if action == "script" and not isinstance(target, dict):
                raise ValueError("Provide the topic and settings for the script.")
            if action != "script" and target is not None and (
                action not in _TARGETS or not isinstance(target, str)
            ):
                raise ValueError("Choose a scene or character for this job.")
            target = deepcopy(target)
            self._lines.clear()
            self._stop.clear()
            self._job = {**_idle(pid), "action": action, "target": target, "state": "running"}
            thread = Thread(target=self._work, args=(pid, action, target), daemon=True, name="vidgen")
            try:
                thread.start()
            except RuntimeError as exc:
                self._job.update(state="failed", error=str(exc))
                raise

    def status(self, pid=None):
        with self._lock:
            if pid is not None and self._job["pid"] != pid:
                return {**_idle(pid), "log": []}
            return {**deepcopy(self._job), "log": list(self._lines)}

    def stop(self):
        with self._lock:
            if self._job["state"] == "running":
                self._stop.set()

    def _check_stop(self):
        if self._stop.is_set():
            raise _Stopped

    def _log(self, message):
        with self._lock:
            self._lines.extend(str(message).splitlines())

    def _progress(self, step, done, total, *, log=False):
        with self._lock:
            self._job.update(step=step, done=done, total=total)
            if log:
                self._lines.append(f"[vidgen] {step} ({done} of {total})")

    def _work(self, pid, action, target):
        state, error = "done", None
        try:
            self._check_stop()
            if action == "script":
                self._progress(action, 0, 1, log=True)
                self._write_script(pid, target)
                self._progress(action, 1, 1, log=True)
            else:
                directory = project.folder(pid)
                data = project.load(pid)
                for step in _ALL if action == "all" else (action,):
                    self._check_stop()
                    self._run_step(step, data, directory, target, resume=action == "all")
        except _Stopped:
            state = "stopped"
        except Exception as exc:
            state, error = "failed", str(exc) or type(exc).__name__
            self._log(f"[vidgen] {error}")
        finally:
            with self._lock:
                if state == "done" and self._stop.is_set():
                    state = "stopped"
                self._job.update(state=state, error=error)

    def _write_script(self, pid, target):
        comfy.free_memory()
        # script.write(save=True) always saves under a fresh project ID.
        data = script.write(target.get("topic"), target.get("style", "flat-cartoon"),
                            target.get("language", "id"), target.get("scenes", 8),
                            fmt=target.get("format", "vertical"), save=False)
        data["id"] = pid
        project.save(data)

    def _run_step(self, step, data, directory, target, *, resume):
        if step == "render":
            needed = not resume or not _asset(directory, data.get("output"))
            self._progress(step, 0, int(needed), log=True)
            if needed:
                render.render(directory, log=self._log)
                self._progress(step, 1, 1, log=True)
            return

        rows = data[_TARGETS[step]]
        if target is not None:
            rows = [row for row in rows if row["id"] == target]
            if not rows:
                raise ValueError(f"Unknown VidGen item: {target}.")
        rows = self._pending(step, rows, directory, target, resume)
        self._progress(step, 0, len(rows), log=True)
        if not rows:
            return
        characters = {character["id"]: character for character in data["characters"]}
        if step == "voices":
            self._voices(data, directory, rows, characters)
            return
        comfy.ensure_running(self._log)
        for index, row in enumerate(rows, 1):
            self._check_stop()
            self._picture(step, data, row, characters, directory)
            project.save(data)
            self._progress(step, index, len(rows), log=True)

    @staticmethod
    def _pending(step, rows, directory, target, resume):
        if step == "videos":
            rows = [row for row in rows if row["kind"] == "motion" and _asset(directory, row.get("image"))]
            if target is not None and not rows:
                raise ValueError("Choose a motion scene with an image to generate a video.")
        if step == "voices":
            return [row for row in rows if _voice_needed(directory, row)] if resume else rows
        if target is None and (resume or step == "images"):
            field = "video" if step == "videos" else "image"
            return [row for row in rows if not _asset(directory, row.get(field))]
        return rows

    def _picture(self, step, data, row, characters, directory):
        style, fmt = data["style"], data["format"]
        preset = styles.STYLES[style]
        seed = randbits(32)
        if step == "videos":
            name = comfy.upload_image(_asset(directory, row["image"]))
            width, height = graphs.VIDEO_SIZES[fmt]
            motion = row.get("video_prompt") or row.get("image_prompt", "")
            graph = graphs.video(name, styles.video_prompt(style, motion), preset["negative"],
                                 width, height, frames=121, seed=seed)
            field, relative = "video", f"shots/{row['id']}.mp4"
        else:
            model = preset["image_model"]
            refs = []
            if step == "characters":
                description = f"Full body portrait of ONE single character standing alone, front view, centered, plain white background, nobody else. {row['name']}."
                looks = [row.get("look", "")]
                width, height = graphs.IMAGE_SIZES["vertical"]
                relative = f"chars/{row['id']}.png"
            else:
                description = row.get("image_prompt", "")
                cast = [characters[key] for key in dict.fromkeys(row.get("characters", []))]
                looks = [f"{character['name']}: {character['look']}"
                         for character in cast if character.get("look")]
                paths = [path for character in cast if (path := _asset(directory, character.get("image")))]
                if model == "flux2":
                    refs = [comfy.upload_image(path) for path in paths[:graphs.MAX_REFS]]
                elif paths:
                    self._log("[vidgen] Z-Image Turbo ignores character references.")
                width, height = graphs.IMAGE_SIZES[fmt]
                relative = f"scenes/{row['id']}.png"
            graph = graphs.image(model, styles.image_prompt(style, description, looks),
                                 preset["negative"], width, height, seed, refs=refs)
            field = "image"

        with TemporaryDirectory(dir=directory, prefix="vidgen-") as scratch:
            outputs = comfy.run(graph, Path(scratch), log=self._log)
            output = next((path for path in outputs if path.suffix.lower() == Path(relative).suffix), None)
            if output is None:
                raise RuntimeError(f"ComfyUI did not return the media for {relative}.")
            _place(directory, output, relative)
        row[field] = relative
        if step == "images":
            row["video"] = None
        if step != "characters":
            data["output"] = None

    def _voices(self, data, directory, scenes, characters):
        speakers = {**characters, "narrator": data.get("narrator", {})}
        language = data["language"]
        with TemporaryDirectory(dir=directory, prefix="vidgen-") as scratch:
            scratch = Path(scratch)
            # every line of every scene in ONE voice batch: the voice model loads once,
            # not once per scene (~10 s each)
            plan = []  # (scene, [items])
            for scene in scenes:
                lines = _spoken_lines(scene)
                plan.append((scene, [
                    {"text": line["text"], "voice": _voice(directory, speakers[line["speaker"]]),
                     "out": scratch / f"{scene['id']}-line-{number}.wav"}
                    for number, line in enumerate(lines, 1)]))
            batch = [item for _, items in plan for item in items]
            if batch:
                self._check_stop()
                comfy.free_memory()
                self._log(f"[vidgen] voices: {len(batch)} lines in {sum(1 for _, i in plan if i)} scenes")
                tts.synthesize_many(batch, language=language, log=self._log)
            model = None
            try:
                for index, (scene, items) in enumerate(plan, 1):
                    self._check_stop()
                    if not items:
                        scene.update(audio=None, words=[], duration=3.0)
                    else:
                        combined = scratch / f"{scene['id']}.wav"
                        seconds = _join_wavs([item["out"] for item in items], combined)
                        model = model or _new_whisper()
                        scene_text = " ".join(item["text"].strip() for item in items)
                        segments, _ = model.transcribe(combined.as_posix(), language=language,
                                                       initial_prompt=scene_text, word_timestamps=True)
                        words = [{"word": word.word.strip(), "start": word.start, "end": word.end}
                                 for segment in segments for word in (segment.words or []) if word.word.strip()]
                        relative = f"audio/{scene['id']}.wav"
                        _place(directory, combined, relative)
                        scene.update(audio=relative, words=words, duration=max(1.5, seconds + 0.35))
                    data["output"] = None
                    project.save(data)
                    self._progress("voices", index, len(scenes), log=True)
            finally:
                if model is not None:  # give the GPU back for the next ComfyUI job
                    model.model.unload_model(to_cpu=True)


JOBS = Runner()
