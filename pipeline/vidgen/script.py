"""Write and revise VidGen stories with local Ollama JSON responses."""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request

from ..common import env
from . import project
from .styles import STYLES

MAX_SCENES = 16
MAX_CHARACTERS = 8
MAX_LINES = 6
SYSTEM = (
    "You write short stories for YouTube Shorts. Return a single JSON object. "
    "Use natural, conversational phrasing in the requested story language for titles, banners, narration and dialogue. "
    "Write all image prompts, character appearances and voice designs in English. "
    "Start every image prompt with camera framing such as 'Wide shot' or 'Close-up', then describe "
    "the setting and exactly what each visible character is doing. Use each visible character's "
    "exact name. Leave graphics and text overlays out of the image. "
    "Keep each spoken line to one or two short sentences. Voice designs are short "
    'descriptions in parentheses, such as "(A cheerful middle-aged man)".'
)


def _ask(prompt: str) -> dict:
    base = env("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
    model = env("OLLAMA_MODEL", "gemma4:12b")
    body = {
        "model": model, "stream": False, "think": False, "format": "json", "keep_alive": 0,
        "options": {"temperature": 0.7},
        "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}],
    }

    def call() -> str:
        req = urllib.request.Request(f"{base}/api/chat", data=json.dumps(body).encode("utf-8"),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=120) as response:
            return json.loads(response.read())["message"]["content"]

    try:
        try:
            reply = call()
        except urllib.error.HTTPError as error:
            detail = error.read().decode("utf-8", "replace")
            if error.code != 400 or "think" not in detail.lower():
                raise _http_error(error.code, model) from error
            body.pop("think")
            reply = call()
    except urllib.error.HTTPError as error:
        raise _http_error(error.code, model) from error
    except TimeoutError as error:
        raise RuntimeError("Ollama timed out while writing the script. Try again.") from error
    except urllib.error.URLError as error:
        if isinstance(error.reason, TimeoutError):
            raise RuntimeError("Ollama timed out while writing the script. Try again.") from error
        raise RuntimeError("Could not reach Ollama. Start the Ollama app and try again.") from error
    except (KeyError, IndexError, ValueError, TypeError, OSError) as error:
        raise RuntimeError("Could not read the response from Ollama. Try again.") from error

    if isinstance(reply, str):
        reply = re.sub(r"<think>.*?</think>", "", reply, flags=re.S).strip()
        fence = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", reply, flags=re.S | re.I)
        if fence:
            reply = fence[1]
        try:
            data = json.loads(reply)
            if isinstance(data, dict):
                return data
        except ValueError:
            pass
    raise RuntimeError("Ollama returned an invalid script. Try again.")


def _http_error(status: int, model: str) -> RuntimeError:
    if status == 404:
        return RuntimeError(f"Ollama model {model} is missing. Run ollama pull {model}.")
    return RuntimeError(f"Ollama could not write the script (HTTP {status}). Try again.")


def _text(value, field: str) -> str:
    if not isinstance(value, str):
        return ""
    return value.strip()[:project.TEXT_LIMITS[field]].rstrip()


def _items(value) -> list:
    return value if isinstance(value, list) else []


def _key(value) -> str:
    return value.strip().casefold() if isinstance(value, str) else ""


def _voice(value, default: str) -> str:
    if not isinstance(value, str):
        return default
    detail = value.strip().strip("() ")[:project.TEXT_LIMITS["voice"] - 2].rstrip()
    return f"({detail})" if detail else default


def _lines(value, aliases: dict[str, str]) -> list[dict]:
    if isinstance(value, str):
        value = [value]
    lines = []
    for line in _items(value):
        if isinstance(line, str):
            line = {"speaker": "narrator", "text": line}
        if isinstance(line, dict) and (text := _text(line.get("text"), "text")):
            speaker = aliases.get(_key(line.get("speaker")), "narrator")
            lines.append({"speaker": speaker, "text": text})
            if len(lines) == MAX_LINES:
                break
    return lines


def write(topic: str, style: str, language: str = "id", scenes: int = 8,
          fmt: str = "vertical", *, save: bool = False) -> dict:
    """Write a complete story and optionally persist it as a project."""
    if not isinstance(topic, str) or not topic.strip() or len(topic) > 4000:
        raise ValueError("Topic must be text with 1 to 4000 characters.")
    if type(scenes) is not int:
        raise ValueError("Scene count must be an integer.")
    scenes = min(MAX_SCENES, max(1, scenes))
    data = project.create(_text(topic, "title"), style, fmt, language)
    preset = STYLES[style]
    story = _ask(
        f"Story idea: {topic.strip()}\n"
        f"Story language: {language}. Visual style: {preset['description']} Frame: {fmt}.\n"
        f"Write exactly {scenes} scenes for a 30–90 second Short. "
        "Use a strong hook in scene one and end with a clear twist or punchline. "
        "Aim for 75–180 spoken words across the full story. "
        f"Use up to {MAX_CHARACTERS} recurring characters. Give each a distinct visual description. "
        "Use exact character names in each scene's characters list and for speakers, "
        "and use narrator for narration. Make the characters list match the people shown in "
        "image_prompt exactly. Speakers may be off camera. "
        f"Camera must be one of {', '.join(project.CAMERAS)}. "
        "Use a short ALL-CAPS headline or an empty string for banner.\n"
        'JSON shape: {"title":"...", "narrator":{"voice":"(...)"}, '
        '"characters":[{"name":"...","look":"...","voice":"(...)"}], '
        '"scenes":[{"image_prompt":"...","characters":["..."],"camera":"zoom-in",'
        '"banner":"...","lines":[{"speaker":"narrator","text":"..."}]}]}.'
    )
    data["title"] = _text(story.get("title"), "title") or data["title"]
    narrator = story.get("narrator")
    if isinstance(narrator, dict):
        data["narrator"]["voice"] = _voice(narrator.get("voice"), project.NARRATOR_VOICE)

    aliases = {}
    for candidate in _items(story.get("characters")):
        if not isinstance(candidate, dict):
            continue
        name = _text(candidate.get("name"), "name")
        if not name or _key(name) in aliases or _key(name) == "narrator":
            continue
        character = project.add_character(
            data, name=name, look=_text(candidate.get("look"), "look"),
            voice=_voice(candidate.get("voice"), "(A clear, expressive adult voice)"),
        )
        aliases[_key(candidate.get("name"))] = aliases[_key(name)] = character["id"]
        if len(data["characters"]) == MAX_CHARACTERS:
            break
    aliases.update((character["id"], character["id"]) for character in data["characters"])
    names = sorted((c["name"] for c in data["characters"]), key=len, reverse=True)
    named_character = re.compile(r"(?<!\w)(?:" + "|".join(map(re.escape, names)) + r")(?!\w)", re.I)

    for candidate in _items(story.get("scenes")):
        if not isinstance(candidate, dict) or not candidate:
            continue
        cast = list(dict.fromkeys(aliases[key] for name in _items(candidate.get("characters"))
                                  if (key := _key(name)) in aliases))
        camera = _key(candidate.get("camera")).replace(" ", "-")
        prompt = _text(candidate.get("image_prompt"), "image_prompt")
        if prompt and names:
            # Explicit names in the image prompt take precedence over model-supplied cast lists.
            named_cast = list(dict.fromkeys(aliases[_key(name)] for name in named_character.findall(prompt)
                                           if _key(name) in aliases))
            cast = named_cast or cast
        if not prompt:
            visible = ", ".join(c["name"] for c in data["characters"] if c["id"] in cast)
            prompt = f"Wide shot of {visible} in the story setting." if visible else "Wide shot of the story setting."
        project.add_scene(
            data, image_prompt=prompt, characters=cast,
            camera=camera if camera in project.CAMERAS else "none",
            banner=_text(_text(candidate.get("banner"), "banner").upper(), "banner"),
            lines=_lines(candidate.get("lines"), aliases),
        )
        if len(data["scenes"]) == scenes:
            break
    if not data["scenes"]:
        raise RuntimeError("Ollama returned no scenes for the story. Try again.")
    if save:
        project.save(data)
    return data


def rewrite_scene(data: dict, scene_id: str, instruction: str) -> dict:
    """Replace one scene's image prompt and dialogue in memory and return the scene."""
    if not isinstance(instruction, str) or not instruction.strip() or len(instruction) > 4000:
        raise ValueError("Rewrite instruction must be text with 1 to 4000 characters.")
    scene = next((scene for scene in data["scenes"] if scene["id"] == scene_id), None)
    if scene is None:
        raise ValueError(f"Unknown VidGen ID: {scene_id}.")
    story = {
        "title": data["title"], "language": data["language"], "format": data["format"],
        "style": STYLES[data["style"]]["description"],
        "characters": [{key: c.get(key) for key in ("id", "name", "look")} for c in data["characters"]],
        "scenes": [{key: s.get(key) for key in ("id", "image_prompt", "characters", "lines")}
                   for s in data["scenes"]],
    }
    result = _ask(
        f"Rewrite only scene {scene_id} in the story below. Keep the continuity and visible cast. "
        f"Write the dialogue in {data['language']} and use the existing character IDs as speakers "
        "(or narrator). Return an object with image_prompt and lines, where each line has "
        f"speaker and text.\nInstruction: {instruction.strip()}\n"
        f"Story: {json.dumps(story, ensure_ascii=False)}"
    )
    aliases = {key: c["id"] for c in data["characters"] for key in (_key(c["name"]), c["id"])}
    prompt = _text(result.get("image_prompt"), "image_prompt")
    lines = result.get("lines")
    changes = {}
    if prompt:
        changes["image_prompt"] = prompt
    if isinstance(lines, (list, str)):
        changes["lines"] = _lines(lines, aliases)
    if not changes:
        raise RuntimeError("Ollama returned no changes for the scene. Try again.")
    return project.update_scene(data, scene_id, changes)
