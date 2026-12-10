# VidGen (AI-generated Shorts)

Switch to VidGen at the top of the app. It has its own storyboard projects and
output folder. Script writing, asset generation and rendering run locally. See
the [README](../README.md#vidgen-ai-videos) for Windows setup and model files.

## Tools

| Job | Tool | Where |
|---|---|---|
| Story / script | Ollama `gemma4:12b` (already used for titles) | `pipeline/vidgen/script.py` |
| Images | FLUX.2 klein 4B and Z-Image Turbo (Apache-2.0) | ComfyUI |
| Motion shots | Wan 2.2 TI2V-5B image-to-video (Apache-2.0) | ComfyUI |
| Voice | VoxCPM2 (Apache-2.0), with voice design or cloning | Separate Python venv |
| Captions and banners | faster-whisper `large-v3` for word timing, ASS and FFmpeg for burn-in | App environment |

`COMFYUI_DIR` points to the Windows portable root, which defaults to
`C:\Users\user\ComfyUI\ComfyUI_windows_portable`. The app starts it on demand
and uses `COMFYUI_URL` (default `http://127.0.0.1:8188`). `VIDGEN_TTS_PYTHON`
points to the separate venv's `Scripts\python.exe`.

## Project files

Each project has a `project.json` in `work/_vidgen/<id>/`. For example,

```json
{
  "id": "20261210-153000-abcd",
  "title": "Mobil baru Dudung",
  "style": "flat-cartoon",
  "format": "vertical",
  "language": "id",
  "narrator": {"voice": "(A warm adult male narrator, calm)"},
  "characters": [
    {"id": "c1", "name": "Dudung", "look": "a thin man in a conical straw hat and green shirt",
     "voice": "(A cheerful middle-aged man)", "image": "chars/c1.png"}
  ],
  "scenes": [
    {"id": "s1", "kind": "still",
     "image_prompt": "Dudung proudly polishing a new white car in front of a village house, morning",
     "characters": ["c1"], "camera": "zoom-in",
     "banner": "NABUNG 5 TAHUN DEMI EMAK",
     "lines": [{"speaker": "narrator", "text": "Lima tahun Dudung menabung..."},
               {"speaker": "c1", "text": "Akhirnya lunas juga!"}],
     "image": "scenes/s1.png", "video": null,
     "audio": "audio/s1.wav", "words": [{"word": "Lima", "start": 0.0, "end": 0.3}], "duration": 4.2}
  ],
  "output": "final.mp4"
}
```

Asset paths are relative to the project folder. Character portraits go into
`chars/`, scene images into `scenes/`, Wan MP4s into `shots/`, and combined scene
WAVs into `audio/`. Rendered scene intermediates are cached in `build/`. Word
times are relative to each scene's WAV. Camera choices are `zoom-in`, `zoom-out`,
`pan-left`, `pan-right` and `none`.

## Module contracts

- `project.py` creates and edits project dictionaries in memory. `save(data)`
  validates and atomically writes `project.json`. `load(pid)`, `list_projects()`
  and `delete(pid)` manage stored projects.
- `script.write(topic, style, language="id", scenes=8, fmt="vertical", *, save=False)`
  returns a project dictionary via Ollama (`OLLAMA_MODEL`, default `gemma4:12b`).
  The job runner saves that draft under the selected project ID.
- `styles.py` provides each preset's image model, positive prompt text,
  negative prompt, default scene kind and motion hint. Realistic uses Z-Image
  Turbo. Semi-realistic, Pixar / Disney 3D, Anime, Roblox, Flat Cartoon and
  Stickman use FLUX. FLUX accepts up to three character reference images per
  scene. Z-Image uses text descriptions for character appearance. Both distilled
  image graphs use zero negative conditioning, so the positive prompt requests
  a clean image without text or UI and specifies the count of described characters.
- `comfy.ensure_running(log=print)` starts or reuses the ComfyUI server.
  `comfy.upload_image(path)` returns an uploaded name. `comfy.run(graph, out_dir,
  timeout=1800, log=print)` downloads output files and returns their paths.
- `graphs.image(model, prompt, negative, width, height, seed, refs=())` and
  `graphs.video(image_name, prompt, negative, width, height, frames=121, seed=0)`
  return ComfyUI API workflow dictionaries. Wan writes an H.264 MP4 at 24 fps.
- `tts.synthesize(text, voice, out_wav, language="id", seed=0)` returns the
  generated length in seconds. `tts.synthesize_many(items, language="id", log=print)`
  accepts mappings with `text`, `voice`, `out` and optional `seed`, and returns
  durations in input order. A voice is a parenthesized design description or
  a reference WAV path. `tts_worker.py` loads VoxCPM2 once per subprocess batch.
  VoxCPM2 infers the spoken language from the text.
- `generate.JOBS` runs one background job at a time through `start`, `status`
  and `stop`. The voice stage calls `comfy.free_memory()` before running TTS.
  It batches lines across scenes, joins each scene's lines with 0.25 s pauses,
  and runs GPU Whisper for word timestamps before unloading Whisper.
- `render.render(project_dir, log=print)` writes `final.mp4`, records `output`
  in `project.json` and returns the library copy's path.

## App API and job actions

All routes below are under `/api/vidgen/`. The POST routes accept JSON objects
from localhost. `GET projects` lists saved projects. `GET styles` returns presets,
formats, languages, cameras and text limits. `GET project?id=<id>` loads the
project and provides the library path. `GET file?id=<id>&path=<relative-path>`
serves supported project media with byte ranges.

`POST new` creates an empty project from `title` and optional `style`, `format`
and `language`. `POST save` takes `{ "project": {...} }` and merges storyboard
edits while preserving generated fields. `POST delete` takes `{ "id": "..." }`
and removes the working project folder. The library copy stays available.

`POST run` takes `{ "id": "...", "action": "...", "target": ... }` and returns
HTTP 202 when the job starts.

| Action | Target and behavior |
| --- | --- |
| `script` | Object with `topic`, optional `scenes` (4–12, default 8), `style`, `language` and `format`. Replaces the storyboard with an Ollama draft. |
| `characters` | Optional character ID (`c1`, etc.). Generates portraits. |
| `images` | Optional scene ID (`s1`, etc.). Without a target, fills missing scene images. Regenerating a scene image clears its motion shot from the storyboard. |
| `videos` | Optional scene ID. Generates Wan shots for Motion scenes that have a scene image. |
| `voices` | Optional scene ID. Produces scene WAVs and caption timings. |
| `render` | Renders the project from its existing assets. |
| `all` | **Make everything** runs `characters` → `images` → `videos` → `voices` → `render`, reusing existing assets and output where available. |

Poll `GET status` with an optional `id` for the state, action, target, current
step, counts, error and recent log. `POST stop` requests a stop between units
of work. VidGen, Clipping and joining jobs exclude each other. Saved prompt or
dialogue edits preserve generated assets, so rerun the affected steps and render
when you want the edits reflected in the video.

## Rendering

- FFmpeg makes 30 fps scene clips. It cover-crops stills with the selected
  camera move. A Motion scene uses its Wan shot when available and falls back
  to its still otherwise. Short shots hold their last frame. Long shots trim
  to the scene duration.
- Scene length is the probed WAV duration plus 0.35 s, with a 1.5 s minimum.
  Scenes without audio last 3 s. The default fade overlaps eight frames at
  30 fps. The project JSON also accepts `"transition": "cut"`. Scene starts
  drive audio, captions and banners. An optional project-relative `music.path`
  loops under the voices, ducks during speech and uses `music.volume` (default
  `0.12`).
- `captions.build_ass` groups and highlights words scene by scene, and
  `captions.title_dialogue` adds each scene banner. The vertical (1080x1920)
  format uses `captions.frame("story")` with captions 300 px from the bottom
  and the banner centered 300 px from the top. Landscape (1920x1080) and square
  (1080x1080) use their corresponding caption layouts.
- The renderer saves `work/_vidgen/<id>/final.mp4` and copies it to
  `<Clipping folder>/VidGen/<date> <title>.mp4` using a filename-safe title.
