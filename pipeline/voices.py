"""Named voices: who's speaking in a clip, in their own caption color and with
their profile picture beside their line.

One library for every channel, <Clipping folder>/voices/people.json, holds the
people the app knows: a name, a color, their YouTube handle and picture (when
sampled from YouTube, see enroll.py) and a few voice-prints (pyannote
embeddings). A person is the same person in anyone's video, so Miko is
recognized in Suisei's stream too.

In CAPTION_SPEAKERS=voices mode every caption word carries the speaker
detection's voice label for its section ("v:SPEAKER_01"). Each voice is matched
to a person by its voice-print, the people of this video (its streamer and the
streamers tagged in its description) first; a voice that matches nobody is
captioned in plain white. Each voice gets its own caption row, so people talking
over each other don't cut each other's lines off.

The clip is rendered once without captions (clip_XX.base.mp4) and its words and
voices are kept in clip_XX.voices.json, so a correction ("this voice is Suisei",
"hide this one") only rebuilds the captions and burns them onto the base again,
and teaches that person the voice.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import time
import uuid
from pathlib import Path

import numpy as np

from .common import env

PEOPLE_COLORS = ["#FFD700", "#4FC3F7", "#FF6B9A", "#7CFC5A", "#FFA040", "#C792EA", "#18FFFF", "#F06292",
                 "#FFEB3B", "#2979FF", "#FF3D3D", "#00C853"]
UNKNOWN_COLOR = "#FFFFFF"
MAX_SAMPLES = 20
MAX_ROWS = 4  # caption rows on screen at once; more voices share them


def _unit(v) -> np.ndarray:
    v = np.asarray(v, dtype=float)
    n = np.linalg.norm(v)
    return v / n if n and np.isfinite(n) else np.zeros_like(v)


def _threshold() -> float:
    return float(env("VOICE_MATCH", "0.55"))


# --- the library --------------------------------------------------------------
def voices_dir() -> Path:
    from .export import library_root
    return library_root() / "voices"


def library_file() -> Path:
    return voices_dir() / "people.json"


def avatar_file(person: dict) -> Path | None:
    name = person.get("avatar")
    path = voices_dir() / "avatars" / name if name else None
    return path if path and path.is_file() else None


def _migrate() -> dict:
    """The first time: the per-channel libraries and streamer voice-prints of
    earlier versions become one library."""
    people: list[dict] = []
    folder = voices_dir()
    for f in sorted(folder.glob("*.people.json")):
        try:
            old = json.loads(f.read_text(encoding="utf-8")).get("people", [])
        except (OSError, ValueError):
            continue
        channel = f.name.removesuffix(".people.json")
        for p in old:
            person = new_person(people, channel if p.get("streamer") else p.get("name", ""), p.get("color"))
            person["samples"] = p.get("samples", [])
            if p.get("streamer"):
                person["channel"] = channel
    for f in sorted(folder.glob("*.json")):
        if f.name.endswith(".people.json") or f.name == "people.json":
            continue
        channel = f.stem
        if any(p.get("channel") == channel for p in people):
            continue
        try:
            emb = json.loads(f.read_text(encoding="utf-8"))["embedding"]
        except (OSError, ValueError, KeyError):
            continue
        person = new_person(people, channel)
        person["channel"] = channel
        learn(person, emb)
    return {"people": people, "skipped": {}}


def load_library() -> dict:
    """{"people": [person, ...], "skipped": {handle: {"date", "why"}}}

    person: {id, name, color, samples: [embedding, ...], handle?, channel_id?,
    channel?, avatar? (file in voices/avatars), sampled_from?: [video ids]}"""
    try:
        lib = json.loads(library_file().read_text(encoding="utf-8"))
        lib.setdefault("skipped", {})
        return lib
    except (OSError, ValueError):
        return _migrate()


def save_library(lib: dict) -> None:
    path = library_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(lib, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def load_people() -> list[dict]:
    return load_library()["people"]


def save_people(people: list[dict]) -> None:
    lib = load_library()
    lib["people"] = people
    save_library(lib)


def public(people: list[dict]) -> list[dict]:
    return [{"id": p["id"], "name": p["name"], "color": p["color"], "samples": len(p.get("samples", [])),
             "handle": p.get("handle", ""), "channel": bool(p.get("channel_id")), "avatar": bool(avatar_file(p)),
             "sampled": len(p.get("sampled_from", []))} for p in people]


def new_person(people: list[dict], name: str, color: str | None = None) -> dict:
    used = {p["color"] for p in people}
    number = max([int(p["id"][1:]) for p in people if p["id"][1:].isdigit()] + [0]) + 1
    person = {"id": f"p{number}", "name": " ".join(str(name).split())[:40] or f"Person {number}",
              "color": color or next((c for c in PEOPLE_COLORS if c not in used), PEOPLE_COLORS[number % 12]),
              "samples": []}
    people.append(person)
    return person


def find_person(people: list[dict], handle: str = "", channel_id: str = "", channel: str = "") -> dict | None:
    for p in people:
        if (handle and p.get("handle", "").lower() == handle.lower()) or \
                (channel_id and p.get("channel_id") == channel_id):
            return p
    if channel:  # a streamer saved by channel name before handles were kept
        return next((p for p in people if p.get("channel") == channel and not p.get("handle")), None)
    return None


def _sources(person: dict) -> list:
    """Pad older libraries, which have embeddings but no source records."""
    samples = person.setdefault("samples", [])
    sources = person.setdefault("sources", [])
    person["sources"] = (sources[:len(samples)] + [None] * len(samples))[:len(samples)]
    return person["sources"]


def _snippet_path(person: dict, source: dict | None) -> Path | None:
    name = source.get("audio") if isinstance(source, dict) else None
    if not re.fullmatch(r"[0-9a-f]{32}\.m4a", str(name or "")):
        return None
    if not re.fullmatch(r"p[0-9]+", str(person.get("id", ""))):
        return None
    return voices_dir() / "samples" / person["id"] / name


def _clean_snippets(person: dict, old_sources: list, new_sources: list) -> None:
    kept = {s.get("audio") for s in new_sources if isinstance(s, dict)}
    for source in old_sources:
        path = _snippet_path(person, source)
        if path and path.name not in kept:
            path.unlink(missing_ok=True)


def save_snippet(person: dict, source: dict, media: Path, start: float, end: float) -> dict:
    """Keep at most ten seconds of the speech used for this embedding."""
    from .captions import find_ffmpeg
    source = dict(source)
    if not media.is_file() or end <= start:
        return source
    name = f"{uuid.uuid4().hex}.m4a"
    path = _snippet_path(person, {"audio": name})
    if path is None:
        return source
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        subprocess.run([find_ffmpeg(), "-v", "error", "-y", "-ss", str(max(0, start)),
                        "-t", str(min(10.0, end - start)), "-i", str(media), "-vn",
                        "-c:a", "aac", "-b:a", "64k", str(path)], check=True)
        source["audio"] = name
    except (OSError, subprocess.CalledProcessError):
        path.unlink(missing_ok=True)
    return source


def set_samples(person: dict, samples: list, sources: list, core_samples: int) -> None:
    old_sources = _sources(person)[:]
    pairs = list(zip(samples, (sources + [None] * len(samples))[:len(samples)]))
    core = min(max(0, core_samples), len(pairs))
    if len(pairs) > MAX_SAMPLES:
        excess = len(pairs) - MAX_SAMPLES
        # Automatic samples can age out; a person's deliberate additions cannot.
        candidates = [i for i in range(core, len(pairs))
                      if not isinstance(pairs[i][1], dict) or pairs[i][1].get("added_by") != "user"]
        candidates += [i for i in range(core)
                       if not isinstance(pairs[i][1], dict) or pairs[i][1].get("added_by") != "user"]
        if excess > len(candidates):
            raise ValueError(f"{person.get('name', 'This person')} has {MAX_SAMPLES} samples. Remove one before adding another.")
        removed = set(candidates[:excess])
        core -= sum(i < core for i in removed)
        pairs = [pair for i, pair in enumerate(pairs) if i not in removed]
    person["samples"] = [sample for sample, _ in pairs]
    person["sources"] = [source for _, source in pairs]
    person["core_samples"] = min(core, len(pairs))
    _clean_snippets(person, old_sources + sources, person["sources"])


def learn(person: dict, embedding, source: dict | None = None) -> None:
    """Add a voice-print; keep source records aligned when older samples drop."""
    if embedding is None:
        return
    if isinstance(source, dict) and source.get("added_by") == "user" and len(person.get("samples", [])) >= MAX_SAMPLES:
        raise ValueError(f"{person.get('name', 'This person')} has {MAX_SAMPLES} samples. Remove one before adding another.")
    sources = _sources(person)[:]
    samples = person["samples"][:] + [_unit(embedding).round(5).tolist()]
    set_samples(person, samples, sources + [source], int(person.get("core_samples", 0)))


def remove_sample(person: dict, index: int) -> None:
    sources = _sources(person)[:]
    if not 0 <= index < len(person["samples"]):
        raise ValueError("Unknown voice sample.")
    samples = person["samples"][:]
    samples.pop(index)
    sources.pop(index)
    core = int(person.get("core_samples", 0)) - (index < int(person.get("core_samples", 0)))
    set_samples(person, samples, sources, core)


def forget_samples(person: dict) -> None:
    folder = voices_dir() / "samples" / str(person.get("id", ""))
    if re.fullmatch(r"p[0-9]+", str(person.get("id", ""))) and folder.is_dir():
        shutil.rmtree(folder)


def sample_details(person: dict) -> list[dict]:
    sources = _sources(person)
    out = []
    scores = [score(sample, person) for sample in person["samples"]]
    for i, source in enumerate(sources):
        source = source if isinstance(source, dict) else {}
        entry = {"n": i, "source": {k: v for k, v in source.items() if k != "audio"},
                 "audio": bool((path := _snippet_path(person, source)) and path.is_file()),
                 "match": round(scores[i], 2)}
        entry["outlier"] = len(scores) > 1 and scores[i] < max(scores) - .15
        out.append(entry)
    return out


def sample_audio_file(person: dict, index: int) -> Path | None:
    sources = _sources(person)
    if not isinstance(index, int) or not 0 <= index < len(sources):
        return None
    path = _snippet_path(person, sources[index])
    return path if path and path.is_file() else None


def profile(person: dict) -> np.ndarray:
    """The person's voice: the average of their voice-prints."""
    return _unit(np.mean([_unit(x) for x in person["samples"]], axis=0))


def score(embedding, person: dict) -> float:
    if not person.get("samples"):
        return -1.0
    return float(_unit(embedding) @ profile(person))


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
    best = max(people, key=lambda p: score(embedding, p), default=None)
    return best["id"] if best and score(embedding, best) >= _threshold() else None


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
    """Each voice in the clip with who it is (override, else voice-print match: the
    video's own people first, then everyone else) and its color, in the order
    they first speak."""
    by_id = {p["id"]: p for p in people}
    order = list(dict.fromkeys(w["voice"] for w in data["words"] if w.get("voice")))
    overrides = data.get("overrides", {})
    # people you've assigned by hand aren't matched to another voice automatically
    open_voices = {k: v for k, v in data["voices"].items() if k not in overrides and not k.startswith("p:")}
    hand = {p for p in overrides.values() if p != "hide"}
    taken = set(hand)
    taken |= {k[2:] for k in data["voices"] if k.startswith("p:") and k not in overrides}
    here = set(data.get("people", []))
    auto = auto_matches(open_voices, [p for p in people if p["id"] in here], taken)
    auto.update(auto_matches({k: v for k, v in open_voices.items() if k not in auto},
                             [p for p in people if p["id"] not in here], taken | set(auto.values())))
    out, n = [], 0
    for key in order:
        if key.startswith("p:") and key[2:] in by_id and key[2:] not in hand:
            auto[key] = key[2:]  # recognized turn by turn when the clip was made
        info = data["voices"].get(key, {})
        chosen = overrides.get(key)
        person = by_id.get(chosen) if chosen not in (None, "hide") else None
        is_auto = chosen is None
        if is_auto:
            person = by_id.get(auto.get(key, ""))
        hidden = chosen == "hide"
        if not person and not hidden:
            n += 1
        out.append({"key": key, "person": person["id"] if person else None,
                    "name": person["name"] if person else f"Unknown voice {n}" if not hidden else "Hidden",
                    "color": person["color"] if person else UNKNOWN_COLOR, "hidden": hidden, "auto": is_auto,
                    "avatar": bool(person and avatar_file(person)),
                    "seconds": info.get("seconds", 0), "sample": info.get("sample", [0, 0])})
    return out


def _ring_avatar(src: Path, color: str, size: int, out: Path) -> Path:
    """The person's round picture with a ring in their color, size x size."""
    from PIL import Image, ImageDraw
    big = size * 4
    pic = Image.open(src).convert("RGBA").resize((big, big), Image.LANCZOS)
    ring = max(8, big // 18)
    canvas = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas)
    draw.ellipse((0, 0, big - 1, big - 1), fill=color)
    inner = Image.new("L", (big, big), 0)
    ImageDraw.Draw(inner).ellipse((ring, ring, big - 1 - ring, big - 1 - ring), fill=255)
    canvas.paste(pic, (0, 0), inner)
    canvas.resize((size, size), Image.LANCZOS).save(out)
    return out


def burn(final: Path, people: list[dict] | None = None) -> Path:
    """(Re)make the clip: its saved words, a row and a color per voice, the person's
    picture beside their row, burned onto the base."""
    from .captions import Word, build_ass, build_voice_rows, encoder_args, find_ffmpeg
    data = json.loads(data_file(final).read_text(encoding="utf-8"))
    people = load_people() if people is None else people
    by_id = {p["id"]: p for p in people}
    voices = {v["key"]: v for v in resolve(data, people)}
    words = [Word(w["text"], w["start"], w["end"], w.get("streamer", True), w.get("voice"))
             for w in data["words"] if not voices.get(w.get("voice") or "", {}).get("hidden")]
    ass = final.with_suffix(".ass")
    colors = {k: v["color"] for k, v in voices.items()}
    title, layout = data.get("title", ""), data.get("layout", "split")
    shown = {w.voice for w in words if w.voice}
    if len(shown) <= 1:  # only one person talks: the usual captions, no color or picture
        build_ass(words, ass, "all", title, layout)
        rows = []
    elif data.get("style") == "colors":  # one line, colored by who's speaking, no pictures
        build_ass(words, ass, "voices", title, layout, colors=colors)
        rows = []
    else:
        rows = build_voice_rows(words, ass, colors, title, layout)
    inputs, graph, last = [], [], "0:v"
    for i, row in enumerate(rows):
        person = by_id.get(voices.get(row["voice"], {}).get("person") or "")
        pic = avatar_file(person) if person else None
        if not pic or not row["shown"]:
            continue
        png = final.with_name(f"{final.stem}.avatar{i}.png")
        _ring_avatar(pic, person["color"], row["size"], png)
        inputs += ["-i", str(png.resolve())]
        when = "+".join(f"between(t,{a:.2f},{b:.2f})" for a, b in row["shown"])
        graph.append(f"[{last}][{len(inputs) // 2}:v]overlay=x={row['x']}:y={row['y']}:enable='{when}'[a{i}]")
        last = f"a{i}"
    graph.append(f"[{last}]subtitles={ass.name}[out]")
    pending = final.with_name(final.stem + ".tmp.mp4")
    try:
        subprocess.run([find_ffmpeg(), "-y", "-loglevel", "error", "-i", str(base_file(final).resolve()),
                        *inputs, "-filter_complex", ";".join(graph), "-map", "[out]", "-map", "0:a?",
                        *encoder_args(), "-pix_fmt", "yuv420p", "-c:a", "copy", "-movflags", "+faststart",
                        str(pending.resolve())], check=True, cwd=ass.parent)
    finally:
        for png in final.parent.glob(f"{final.stem}.avatar*.png"):
            png.unlink(missing_ok=True)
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
    people = load_people()
    return {"channel": data.get("channel", ""), "voices": resolve(data, people), "people": public(people)}


def assign(final: Path, key: str, to) -> dict:
    """Say who a voice in this clip is: a person id, {"name", "color"} for a new
    person, "hide", or "auto" (back to voice-print matching). Teaches the person
    the voice, then re-burns the captions."""
    path = data_file(final)
    data = json.loads(path.read_text(encoding="utf-8"))
    if key not in data["voices"]:
        raise ValueError("That voice isn't in this clip.")
    people = load_people()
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
        voice = data["voices"][key]
        span = voice.get("sample") or [0, 0]
        source = {"kind": "clip", "title": final.name, "clip_file": str(final),
                  "range": [round(float(span[0]), 2), round(float(span[1]), 2)]}
        if voice.get("embedding") is not None:
            source = save_snippet(person, source, final, float(span[0]), float(span[1]))
            learn(person, voice["embedding"], source)
        overrides[key] = person["id"]
        save_people(people)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    burn(final, people)
    return clip_info(final)


def today() -> str:
    return time.strftime("%Y-%m-%d")
