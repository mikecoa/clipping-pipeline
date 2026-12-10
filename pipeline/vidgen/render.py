"""Render a VidGen project and export the finished video to the local library."""
from __future__ import annotations

import hashlib
import json
import math
import shutil
import subprocess
from datetime import date
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory

from .. import captions, export

FORMATS = {
    "vertical": (1080, 1920, "story"),
    "landscape": (1920, 1080, "landscape"),
    "square": (1080, 1080, "square"),
}
FPS = 30
# Keep picture, speech and captions on the same frame boundaries.
FADE_FRAMES = math.ceil(0.25 * FPS)
SAMPLE_RATE = 48000


def _run(args: list[str], cwd: Path | None = None) -> str:
    result = subprocess.run(args, cwd=cwd, capture_output=True, text=True,
                            encoding="utf-8", errors="replace")
    if result.returncode:
        raise RuntimeError(f"{Path(args[0]).name} failed: {result.stderr.strip()}")
    return result.stdout


def _audio_duration(ffmpeg: str, audio: Path) -> float:
    ff = Path(ffmpeg)
    probe = ff.with_name(ff.name.replace("ffmpeg", "ffprobe"))
    if not probe.is_file() or probe == ff:
        probe = shutil.which("ffprobe") or "ffprobe"
    info = json.loads(_run([str(probe), "-v", "error", "-select_streams", "a:0",
                            "-show_entries", "stream=duration:format=duration",
                            "-of", "json", str(audio)]))
    streams = info.get("streams", [])
    if streams:
        for section in (streams[0], info.get("format", {})):
            duration = section.get("duration")
            if duration not in (None, "N/A") and float(duration) > 0:
                return float(duration)
    raise ValueError(f"No timed audio stream in {audio}")


def _scene_frames(audio_seconds: float | None) -> int:
    seconds = 3.0 if audio_seconds is None else max(1.5, audio_seconds + 0.35)
    return math.ceil(seconds * FPS - 1e-7)


def _scene_starts(lengths: list[int], overlap: int) -> list[int]:
    starts = []
    start = 0
    for frames in lengths:
        starts.append(start)
        start += frames - overlap
    return starts


def _scene_words(words: list[dict], start_frame: int) -> list[captions.Word]:
    offset = start_frame / FPS
    return [captions.Word(word["word"], offset + word["start"], offset + word["end"])
            for word in words]


def _cache_key(source: Path, motion: bool, frames: int, camera: str, format_name: str) -> str:
    stat = source.stat()
    inputs = [1, str(source.resolve()), stat.st_mtime_ns, stat.st_size,
              motion, frames, camera, format_name]
    return hashlib.sha256(json.dumps(inputs).encode()).hexdigest()[:20]


def _cover(width: int, height: int) -> str:
    return (f"scale=w='ceil(max({width},{height}*dar)/2)*2':"
            f"h='ceil(max({height},{width}/dar)/2)*2',crop={width}:{height},setsar=1")


def _still_filter(width: int, height: int, frames: int, camera: str) -> str:
    # Zoompan quantizes crop positions to pixels. Working at twice the canvas
    # size keeps those steps subpixel at output resolution.
    scale = 1 if camera == "none" else 2
    progress = f"(on/{frames - 1})"
    ease = f"({progress}*{progress}*(3-2*{progress}))"
    zoom = {"zoom-in": f"1+0.16*{ease}", "zoom-out": f"1.16-0.16*{ease}",
            "pan-left": "1.16", "pan-right": "1.16", "none": "1"}[camera]
    x_fraction = {"pan-left": f"(1-{ease})", "pan-right": ease}.get(camera, "0.5")
    return (f"{_cover(width * scale, height * scale)},format=yuv444p,"
            f"zoompan=z='{zoom}':x='(iw-iw/zoom)*{x_fraction}':y='(ih-ih/zoom)/2':"
            f"d={frames}:s={width}x{height}:fps={FPS}")


def _scene_clip(ffmpeg: str, build: Path, scratch: Path, source: Path, motion: bool,
                frames: int, camera: str, format_name: str) -> Path:
    key = _cache_key(source, motion, frames, camera, format_name)
    clip = build / f"scene-{key}.mp4"
    if clip.is_file():
        return clip

    width, height, _ = FORMATS[format_name]
    if motion:
        filters = (f"{_cover(width, height)},fps={FPS}:start_time=0:eof_action=pass,"
                   f"tpad=stop_mode=clone:stop={frames}")
    else:
        filters = _still_filter(width, height, frames, camera)
    pending = scratch / clip.name
    _run([ffmpeg, "-nostdin", "-y", "-v", "error", "-filter_threads", "2",
          "-i", str(source), "-map", "0:v:0", "-an", "-vf", filters,
          "-frames:v", str(frames), "-c:v", "libx264", "-preset", "ultrafast", "-crf", "16",
          "-threads:v", "2", "-pix_fmt", "yuv420p", "-video_track_timescale", str(FPS),
          str(pending)])
    pending.replace(clip)
    return clip


def _write_ass(scenes: list[dict], starts: list[int], lengths: list[int],
               ass: Path, layout: str) -> None:
    events = []
    for scene, start, frames in zip(scenes, starts, lengths):
        # Each call groups words from one scene, keeping the next scene's words
        # off screen until its voice starts. All events share the same header.
        words = _scene_words(scene.get("words") or [], start)
        captions.build_ass(words, ass, layout=layout)
        header, marker, dialogue = ass.read_text(encoding="utf-8").partition("\nDialogue:")
        if marker:
            events.append(f"Dialogue:{dialogue.rstrip()}")
        banner = (scene.get("banner") or "").strip()
        if banner:
            events.append(captions.title_dialogue(banner, start / FPS, frames / FPS, layout))
    ass.write_text(header.rstrip() + "\n" + "\n".join(events) + "\n", encoding="utf-8")


def _finish(ffmpeg: str, clips: list[Path], audio: list[Path | None], starts: list[int],
            lengths: list[int], overlap: int, ass: Path, music: Path | None,
            volume: float, output: Path) -> None:
    args = [ffmpeg, "-nostdin", "-y", "-v", "error", "-filter_complex_threads", "2"]
    graph = []
    for clip in clips:
        args += ["-i", str(clip)]

    video = "[0:v]"
    if overlap and len(clips) > 1:
        for index, start in enumerate(starts[1:], 1):
            mixed = f"[fade{index}]"
            graph.append(f"{video}[{index}:v]xfade=transition=fade:"
                         f"duration={overlap / FPS:.9f}:offset={start / FPS:.9f}{mixed}")
            video = mixed
    elif len(clips) > 1:
        inputs = "".join(f"[{index}:v]" for index in range(len(clips)))
        graph.append(f"{inputs}concat=n={len(clips)}:v=1:a=0[joined]")
        video = "[joined]"
    graph.append(f"{video}subtitles={ass.name}[video]")

    next_input = len(clips)
    stereo = f"aformat=sample_fmts=fltp:sample_rates={SAMPLE_RATE}:channel_layouts=stereo"
    for index, (source, frames) in enumerate(zip(audio, lengths)):
        # Remove the overlap from the trailing pause. Speech starts with the
        # incoming picture, and the outgoing voice plays at full length.
        span = frames if index + 1 == len(audio) else frames - overlap
        samples = span * (SAMPLE_RATE // FPS)
        if source is None:
            stream = f"anullsrc=r={SAMPLE_RATE}:cl=stereo,{stereo}"
        else:
            args += ["-i", str(source)]
            stream = f"[{next_input}:a:0]{stereo},apad"
            next_input += 1
        graph.append(f"{stream},atrim=end_sample={samples},asetpts=N/SR/TB[a{index}]")
    inputs = "".join(f"[a{index}]" for index in range(len(audio)))
    graph.append(f"{inputs}concat=n={len(audio)}:v=0:a=1[voice]")

    sound = "[voice]"
    if music is not None:
        args += ["-stream_loop", "-1", "-i", str(music)]
        samples = (starts[-1] + lengths[-1]) * (SAMPLE_RATE // FPS)
        graph += ["[voice]asplit[main][sidechain]",
                  f"[{next_input}:a:0]{stereo},atrim=end_sample={samples},asetpts=N/SR/TB[music]",
                  "[music][sidechain]sidechaincompress=threshold=0.025:ratio=8:"
                  f"attack=15:release=250,volume={volume}[ducked]",
                  "[main][ducked]amix=inputs=2:duration=first:normalize=0,"
                  "alimiter=limit=0.95:level=0:latency=1[mix]"]
        sound = "[mix]"

    _run([*args, "-filter_complex", ";".join(graph), "-map", "[video]", "-map", sound,
          *captions.encoder_args(), "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k",
          "-movflags", "+faststart", str(output)], cwd=ass.parent)


def _export(final: Path, title: str) -> Path:
    name = export.safe_name(f"{date.today()} {title}")
    destination = export.library_root() / "VidGen" / f"{name}.mp4"
    destination.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=destination.parent, suffix=".mp4", delete=False) as pending:
        temporary = Path(pending.name)
    try:
        shutil.copyfile(final, temporary)
        temporary.replace(destination)
    finally:
        temporary.unlink(missing_ok=True)
    return destination


def render(project_dir: Path, log=print) -> Path:
    """Build the project and return the exported library path."""
    project_dir = project_dir.resolve()
    project_file = project_dir / "project.json"
    project = json.loads(project_file.read_text(encoding="utf-8"))
    scenes = project.get("scenes") or []
    if not scenes:
        raise ValueError("The VidGen project has no scenes")
    format_name = project.get("format", "vertical")
    _, _, layout = FORMATS[format_name]
    overlap = FADE_FRAMES if project.get("transition", "fade") == "fade" else 0
    binary = captions.find_ffmpeg()
    ffmpeg = str(Path(shutil.which(binary) or binary).resolve())
    build = project_dir / "build"
    build.mkdir(exist_ok=True)
    final = project_dir / "final.mp4"

    with TemporaryDirectory(dir=build) as work:
        scratch = Path(work)
        clips, audio, lengths = [], [], []
        for index, scene in enumerate(scenes, 1):
            log(f"[vidgen] scene {index} of {len(scenes)}")
            voice = project_dir / scene["audio"] if scene.get("audio") else None
            frames = _scene_frames(_audio_duration(ffmpeg, voice) if voice else None)
            shot = project_dir / scene["video"] if scene.get("video") else None
            motion = scene.get("kind") == "motion" and shot is not None and shot.is_file()
            image = scene.get("image")
            if not motion and not image:
                raise ValueError(f"Scene {index} needs an image or a motion clip")
            source = shot if motion else project_dir / image
            camera = scene.get("camera") or "none"
            clips.append(_scene_clip(ffmpeg, build, scratch, source, motion, frames, camera, format_name))
            audio.append(voice)
            lengths.append(frames)

        log("[vidgen] joining scenes and burning captions")
        starts = _scene_starts(lengths, overlap)
        ass = scratch / "captions.ass"
        _write_ass(scenes, starts, lengths, ass, layout)
        music = project.get("music") or {}
        music_path = project_dir / music["path"] if music.get("path") else None
        pending = scratch / final.name
        _finish(ffmpeg, clips, audio, starts, lengths, overlap, ass, music_path,
                float(music.get("volume", 0.12)), pending)
        pending.replace(final)

        # Preserve other fields that may have been edited since rendering began.
        saved = json.loads(project_file.read_text(encoding="utf-8"))
        saved["output"] = final.name
        pending_project = scratch / project_file.name
        pending_project.write_text(json.dumps(saved, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        pending_project.replace(project_file)

    log("[vidgen] exporting video")
    return _export(final, project.get("title") or "Untitled")
