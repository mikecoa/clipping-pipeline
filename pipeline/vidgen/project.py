"""Local VidGen project storage and editing.

Create and edit operations work in memory. Call save to persist the result.
"""

from __future__ import annotations

import json
import re
import shutil
import tempfile
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from ..common import WORK
from .styles import STYLES

ROOT = WORK / "_vidgen"
FORMATS = ("vertical", "landscape", "square")
KINDS = ("still", "motion")
CAMERAS = ("zoom-in", "zoom-out", "pan-left", "pan-right", "none")
NARRATOR_VOICE = "(A warm, clear adult narrator)"
TEXT_LIMITS = {"title": 160, "name": 80, "look": 1000, "voice": 300,
               "image_prompt": 2000, "banner": 80, "text": 350}
_PID = re.compile(r"[0-9]{8}-[0-9]{6}-[0-9a-f]{4}")


def new_id() -> str:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    while True:
        pid = f"{stamp}-{uuid4().hex[:4]}"
        if not (ROOT / pid).exists():
            return pid


def folder(pid: str) -> Path:
    if not isinstance(pid, str) or not _PID.fullmatch(pid):
        raise ValueError("Invalid VidGen project ID.")
    path = ROOT / pid
    if path.resolve() != ROOT.resolve() / pid:
        raise ValueError("Invalid VidGen project folder.")
    return path


def _text(value: str, field: str, *, required: bool = False) -> None:
    limit = TEXT_LIMITS[field]
    if not isinstance(value, str) or len(value) > limit or (required and not value.strip()):
        requirement = f"1 to {limit}" if required else f"up to {limit}"
        raise ValueError(f"{field} must be text with {requirement} characters.")


def _asset(value: str | None) -> None:
    if value is None or value == "":
        return
    if (not isinstance(value, str) or value.startswith(("/", "\\"))
            or ":" in value or "\x00" in value
            or any(part.rstrip(" ") in (".", "..")
                   for part in value.replace("\\", "/").split("/"))):
        raise ValueError("Asset paths must be relative to the VidGen project.")


def _row_ids(rows: list[dict], prefix: str) -> set[str]:
    if not isinstance(rows, list):
        raise ValueError("Project scenes and characters must be lists.")
    ids = set()
    for row in rows:
        rid = row.get("id") if isinstance(row, dict) else None
        if not isinstance(rid, str) or not re.fullmatch(fr"{prefix}[1-9][0-9]*", rid) or rid in ids:
            raise ValueError(f"Invalid or duplicate VidGen {prefix} ID.")
        ids.add(rid)
    return ids


def validate(data: dict) -> None:
    if not isinstance(data, dict):
        raise ValueError("A VidGen project must be an object.")
    folder(data.get("id"))
    _text(data.get("title"), "title", required=True)
    style = data.get("style")
    if not isinstance(style, str) or style not in STYLES:
        raise ValueError("Unknown VidGen style.")
    if data.get("format") not in FORMATS:
        raise ValueError("Format must be vertical, landscape, or square.")
    language = data.get("language")
    if not isinstance(language, str) or not re.fullmatch(r"[a-z]{2}", language):
        raise ValueError("Language must be a two-letter code (for example, id or en).")
    narrator = data.get("narrator", {})
    if not isinstance(narrator, dict):
        raise ValueError("Narrator must be an object.")
    _text(narrator.get("voice", ""), "voice")
    _asset(data.get("output"))

    characters, scenes = data.get("characters"), data.get("scenes")
    character_ids = _row_ids(characters, "c")
    _row_ids(scenes, "s")
    for character in characters:
        _text(character.get("name"), "name", required=True)
        _text(character.get("look", ""), "look")
        _text(character.get("voice", ""), "voice")
        _asset(character.get("image"))
    for scene in scenes:
        if scene.get("kind") not in KINDS:
            raise ValueError("Scene kind must be still or motion.")
        if scene.get("camera") not in CAMERAS:
            raise ValueError("Unknown scene camera move.")
        _text(scene.get("image_prompt", ""), "image_prompt")
        _text(scene.get("banner", ""), "banner")
        cast = scene.get("characters", [])
        if not isinstance(cast, list) or any(not isinstance(c, str) or c not in character_ids for c in cast):
            raise ValueError("Scene characters must refer to character IDs in this project.")
        speakers = character_ids | {"narrator"}
        lines = scene.get("lines", [])
        if not isinstance(lines, list):
            raise ValueError("Scene lines must be a list.")
        for line in lines:
            if not isinstance(line, dict):
                raise ValueError("A scene line must be an object.")
            speaker = line.get("speaker")
            if not isinstance(speaker, str) or speaker not in speakers:
                raise ValueError("A scene line speaker must be the narrator or a character ID.")
            _text(line.get("text"), "text")
        for field in ("image", "video", "audio"):
            _asset(scene.get(field))


def create(title: str, style: str, format: str, language: str) -> dict:
    data = {
        "id": new_id(), "title": title, "style": style, "format": format, "language": language,
        "narrator": {"voice": NARRATOR_VOICE}, "characters": [], "scenes": [], "output": None,
    }
    validate(data)
    return data


def load(pid: str) -> dict:
    path = folder(pid) / "project.json"
    if path.resolve() != path.parent.resolve() / path.name:
        raise ValueError("Invalid VidGen project file.")
    data = json.loads(path.read_text(encoding="utf-8"))
    validate(data)
    if data["id"] != pid:
        raise ValueError("Project ID does not match its folder.")
    return data


def save(data: dict) -> None:
    validate(data)
    directory = folder(data["id"])
    encoded = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    directory.mkdir(parents=True, exist_ok=True)
    temp = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory,
                                         suffix=".tmp", delete=False) as handle:
            temp = Path(handle.name)
            handle.write(encoded)
        temp.replace(directory / "project.json")
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


def list_projects() -> list[dict]:
    summaries = []
    if not ROOT.is_dir():
        return summaries
    for directory in ROOT.iterdir():
        try:
            data = load(directory.name)
            modified = (directory / "project.json").stat().st_mtime
        except (OSError, ValueError):
            continue
        thumbs = (scene.get("image") for scene in data["scenes"])
        thumb = next((image for image in thumbs if _is_asset_file(directory, image)), None)
        summaries.append({
            "id": data["id"], "title": data["title"], "style": data["style"], "format": data["format"],
            "scenes": len(data["scenes"]), "updated": modified,
            "has_output": _is_asset_file(directory, data.get("output")), "thumb": thumb,
        })
    return sorted(summaries, key=lambda row: (row["updated"], row["id"]), reverse=True)


def _is_asset_file(directory: Path, asset: str | None) -> bool:
    if not asset:
        return False
    try:
        path = (directory / asset.replace("\\", "/")).resolve()
        return path.is_relative_to(directory.resolve()) and path.is_file()
    except (OSError, RuntimeError, ValueError):
        return False


def delete(pid: str) -> None:
    shutil.rmtree(folder(pid))


def _index(data: dict, collection: str, rid: str) -> int:
    for index, row in enumerate(data[collection]):
        if row["id"] == rid:
            return index
    raise ValueError(f"Unknown VidGen ID: {rid}.")


def _add(data: dict, collection: str, prefix: str, values: dict) -> dict:
    key = f"_next_{prefix}_id"
    existing = max((int(row["id"][1:]) for row in data[collection]), default=0)
    number = max(data.get(key, 1), existing + 1)
    row = {**deepcopy(values), "id": f"{prefix}{number}"}
    rows = [*data[collection], row]
    validate({**data, collection: rows})
    data[collection].append(row)
    data[key] = number + 1
    return row


def _update(data: dict, collection: str, rid: str, changes: dict) -> dict:
    index = _index(data, collection, rid)
    rows = data[collection].copy()
    rows[index] = {**rows[index], **deepcopy(changes), "id": rid}
    validate({**data, collection: rows})
    data[collection][index] = rows[index]
    return rows[index]


def add_scene(data: dict, scene: dict | None = None, **fields) -> dict:
    values = {"kind": STYLES[data["style"]]["default_kind"], "image_prompt": "", "characters": [],
              "camera": "none", "banner": "", "lines": [], "image": None, "video": None,
              "audio": None, "words": [], "duration": 3.0}
    return _add(data, "scenes", "s", {**values, **(scene or {}), **fields})


def update_scene(data: dict, scene_id: str, changes: dict | None = None, **fields) -> dict:
    return _update(data, "scenes", scene_id, {**(changes or {}), **fields})


def remove_scene(data: dict, scene_id: str) -> dict:
    index = _index(data, "scenes", scene_id)
    data["_next_s_id"] = max(data.get("_next_s_id", 1), int(scene_id[1:]) + 1)
    return data["scenes"].pop(index)


def move_scene(data: dict, scene_id: str, index: int) -> dict:
    """Move a scene to a zero-based position in the final order."""
    current = _index(data, "scenes", scene_id)
    if type(index) is not int or not 0 <= index < len(data["scenes"]):
        raise ValueError("Scene position is out of range.")
    scene = data["scenes"].pop(current)
    data["scenes"].insert(index, scene)
    return scene


def add_character(data: dict, character: dict | None = None, **fields) -> dict:
    values = {"name": "New character", "look": "", "voice": NARRATOR_VOICE, "image": None}
    return _add(data, "characters", "c", {**values, **(character or {}), **fields})


def update_character(data: dict, character_id: str, changes: dict | None = None, **fields) -> dict:
    return _update(data, "characters", character_id, {**(changes or {}), **fields})


def remove_character(data: dict, character_id: str) -> dict:
    index = _index(data, "characters", character_id)
    data["_next_c_id"] = max(data.get("_next_c_id", 1), int(character_id[1:]) + 1)
    for scene in data["scenes"]:
        if "characters" in scene:
            scene["characters"] = [rid for rid in scene["characters"] if rid != character_id]
        for line in scene.get("lines", []):
            if line["speaker"] == character_id:
                line["speaker"] = "narrator"
    return data["characters"].pop(index)
