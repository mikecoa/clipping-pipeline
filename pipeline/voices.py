"""Named voices: who's speaking in a clip, in their own caption color.

A library per channel, <Clipping folder>/voices/<Channel>.people.json, holds the
people you've named, each with a color and a few voice-prints (pyannote
embeddings). The streamer's automatic voice-print (<Channel>.json, speakers.py)
becomes the first person the first time the library is opened.

In CAPTION_SPEAKERS=voices mode every caption word carries the speaker
detection's voice label for its section ("v:SPEAKER_01"). Each voice is matched
to a person by its voice-print; one that matches nobody is an unknown voice and
gets the next of the unknown-voice colors (CAPTION_VOICE_COLORS). The clip is
rendered once without captions (clip_XX.base.mp4) and its words and voices are
kept in clip_XX.voices.json, so a correction ("this voice is Suisei", "hide this
one") only rebuilds the captions and burns them onto the base again, and teaches
that person the voice.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import numpy as np

from .common import env

PEOPLE_COLORS = ["#FFD700", "#4FC3F7", "#FF6B9A", "#7CFC5A", "#FFA040", "#C792EA", "#18FFFF", "#F06292"]
MAX_SAMPLES = 8


def _unit(v) -> np.ndarray:
    v = np.asarray(v, dtype=float)
    n = np.linalg.norm(v)
    return v / n if n and np.isfinite(n) else v * 0


def _threshold() -> float:
    return float(env("VOICE_MATCH", "0.55"))


# --- the library --------------------------------------------------------------
def people_file(channel: str) -> Path:
    from .export import library_root, safe_name
    return library_root() / "voices" / f"{safe_name(channel, 60)}.people.json"


def load_people(channel: str) -> list[dict]:
    """[{id, name, color, samples: [embedding, ...], streamer?}]"""
    path = people_file(channel)
    try:
        return json.loads(path.read_text(encoding="utf-8"))["people"]
    except (OSError, ValueError, KeyError):
        pass
    streamer = path.with_name(path.name.replace(".people.json", ".json"))
    try:
        emb = json.loads(streamer.read_text(encoding="utf-8"))["embedding"]
    except (OSError, ValueError, KeyError):
        return []
    return [{"id": "p1", "name": "Streamer", "color": PEOPLE_COLORS[0], "streamer": True, "samples": [emb]}]


def save_people(channel: str, people: list[dict]) -> None:
    path = people_file(channel)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"people": people}), encoding="utf-8")
    tmp.replace(path)


def public(people: list[dict]) -> list[dict]:
    return [{"id": p["id"], "name": p["name"], "color": p["color"], "samples": len(p.get("samples", []))}
            for p in people]


def new_person(people: list[dict], name: str, color: str | None = None) -> dict:
    used = {p["color"] for p in people}
    number = max([int(p["id"][1:]) for p in people if p["id"][1:].isdigit()] + [0]) + 1
    person = {"id": f"p{number}", "name": " ".join(name.split())[:40] or f"Person {number}",
              "color": color or next((c for c in PEOPLE_COLORS if c not in used), PEOPLE_COLORS[0]),
              "samples": []}
    people.append(person)
    return person


def learn(person: dict, embedding) -> None:
    """Add a voice-print sample (oldest dropped past MAX_SAMPLES)."""
    if embedding is None:
        return
    person.setdefault("samples", []).append(_unit(embedding).round(5).tolist())
    person["samples"] = person["samples"][-MAX_SAMPLES:]


def score(embedding, person: dict) -> float:
    v = _unit(embedding)
    return max((float(_unit(s) @ v) for s in person.get("samples", [])), default=-1.0)


def auto_matches(voices: dict, people: list[dict], taken: set[str] = frozenset()) -> dict[str, str]:
    """Voices -> people by voice-print, one to one: the closest pairs first, and a
    person matches at most one voice in a clip (the detection sometimes finds two
    similar voices; only the closer one is that person)."""
    pairs = sorted(((score(v["embedding"], p), key, p["id"]) for key, v in voices.items() if v.get("embedding")
                    for p in people if p["id"] not in taken), reverse=True)
    out, used = {}, set(taken)
    for value, key, pid in pairs:
        if value >= _threshold() and key not in out and pid not in used:
            out[key] = pid
            used.add(pid)
    return out


def match(embedding, people: list[dict]) -> str | None:
    """The person whose voice-prints this voice is closest to, if close enough."""
    if embedding is None:
        return None
    v = _unit(embedding)
    best, best_score = None, _threshold()
    for p in people:
        for s in p.get("samples", []):
            score = float(_unit(s) @ v)
            if score >= best_score:
                best, best_score = p["id"], score
    return best


# --- one clip -----------------------------------------------------------------
def data_file(final: Path) -> Path:
    return final.with_suffix(".voices.json")


def base_file(final: Path) -> Path:
    return final.with_name(final.stem + ".base.mp4")


def summarize(words: list, embeddings: dict) -> dict:
    """{voice key: {seconds, sample: [start, end] (the longest run), embedding}}"""
    out: dict[str, dict] = {}
    run_key, run_start, run_end = None, 0.0, 0.0

    def close():
        if run_key:
            v = out[run_key]
            if run_end - run_start > v["sample"][1] - v["sample"][0]:
                v["sample"] = [round(run_start, 2), round(run_end, 2)]

    for w in words:
        if not w.voice:
            continue
        v = out.setdefault(w.voice, {"seconds": 0.0, "sample": [w.start, w.start],
                                     "embedding": embeddings.get(w.voice)})
        v["seconds"] = round(v["seconds"] + max(0.0, w.end - w.start), 2)
        if w.voice != run_key or w.start - run_end > 1.0:
            close()
            run_key, run_start = w.voice, w.start
        run_end = w.end
    close()
    return out


def resolve(data: dict, people: list[dict]) -> list[dict]:
    """Each voice in the clip with who it is (override, else voice-print match) and
    its color, in the order they first speak."""
    from .captions import voice_colors
    by_id = {p["id"]: p for p in people}
    order = list(dict.fromkeys(w["voice"] for w in data["words"] if w.get("voice")))
    unknown = [c for c in voice_colors() if c not in {p["color"] for p in people}] or voice_colors()
    overrides = data.get("overrides", {})
    # people you've assigned by hand aren't matched to another voice automatically
    auto = auto_matches({k: v for k, v in data["voices"].items() if k not in overrides}, people,
                        {p for p in overrides.values() if p != "hide"})
    out, n = [], 0
    for key in order:
        info = data["voices"].get(key, {})
        chosen = overrides.get(key)
        person = by_id.get(chosen) if chosen not in (None, "hide") else None
        is_auto = chosen is None
        if is_auto:
            person = by_id.get(auto.get(key, ""))
        hidden = chosen == "hide"
        color = person["color"] if person else unknown[n % len(unknown)]
        if not person and not hidden:
            n += 1
        out.append({"key": key, "person": person["id"] if person else None,
                    "name": person["name"] if person else f"Unknown voice {n}" if not hidden else "Hidden",
                    "color": color, "hidden": hidden, "auto": is_auto,
                    "seconds": info.get("seconds", 0), "sample": info.get("sample", [0, 0])})
    return out


def burn(final: Path, people: list[dict] | None = None) -> Path:
    """(Re)make the clip: its saved words, colored by voice, burned onto the base."""
    from .captions import Word, build_ass, encoder_args, find_ffmpeg
    data = json.loads(data_file(final).read_text(encoding="utf-8"))
    people = load_people(data["channel"]) if people is None else people
    voices = {v["key"]: v for v in resolve(data, people)}
    words = [Word(w["text"], w["start"], w["end"], w.get("streamer", True), w.get("voice"))
             for w in data["words"] if not voices.get(w.get("voice") or "", {}).get("hidden")]
    colors = {k: v["color"] for k, v in voices.items()}
    ass = final.with_suffix(".ass")
    build_ass(words, ass, "voices", data.get("title", ""), data.get("layout", "split"), colors=colors)
    pending = final.with_name(final.stem + ".tmp.mp4")
    subprocess.run([find_ffmpeg(), "-y", "-loglevel", "error", "-i", str(base_file(final).resolve()),
                    "-vf", f"subtitles={ass.name}", "-map", "0:v", "-map", "0:a?", *encoder_args(),
                    "-pix_fmt", "yuv420p", "-c:a", "copy", "-movflags", "+faststart", str(pending.resolve())],
                   check=True, cwd=ass.parent)
    pending.replace(final)
    return final


def find_clip(library_file: Path) -> Path | None:
    """The work file (clip_XX….mp4) whose export is this library file, if it has voices."""
    from .common import WORK
    target = library_file.resolve()
    for manifest in WORK.glob("*/manifest.json"):
        try:
            clips = json.loads(manifest.read_text(encoding="utf-8")).get("clips", [])
        except (OSError, ValueError):
            continue
        for c in clips:
            exported = c.get("exported_file")
            if exported and Path(exported).resolve() == target:
                final = Path(c["file"])
                return final if data_file(final).exists() else None
    return None


def clip_info(final: Path) -> dict:
    data = json.loads(data_file(final).read_text(encoding="utf-8"))
    people = load_people(data["channel"])
    return {"channel": data["channel"], "voices": resolve(data, people), "people": public(people)}


def assign(final: Path, key: str, to) -> dict:
    """Say who a voice in this clip is: a person id, {"name", "color"} for a new
    person, "hide", or "auto" (back to voice-print matching). Teaches the person
    the voice, then re-burns the captions."""
    path = data_file(final)
    data = json.loads(path.read_text(encoding="utf-8"))
    if key not in data["voices"]:
        raise ValueError("That voice isn't in this clip.")
    people = load_people(data["channel"])
    overrides = data.setdefault("overrides", {})
    if to == "auto":
        overrides.pop(key, None)
    elif to == "hide":
        overrides[key] = "hide"
    else:
        if isinstance(to, dict):
            person = new_person(people, str(to.get("name") or ""), to.get("color"))
        else:
            person = next((p for p in people if p["id"] == to), None)
            if person is None:
                raise ValueError("Unknown person.")
        learn(person, data["voices"][key].get("embedding"))
        overrides[key] = person["id"]
        save_people(data["channel"], people)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    burn(final, people)
    return clip_info(final)
