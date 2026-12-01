"""Post text for each clip: the YouTube description and the TikTok/Instagram caption.

Both come from templates in the Clipping folder (created on first use, edit them
freely): youtube_description.txt and tiktok_caption.txt. Placeholders:

    {title}       the clip's caption (its title)
    {handle}      the streamer's YouTube handle, e.g. @WindahBasudara
    {channel}     the streamer's channel name, e.g. Windah Basudara
    {game}        the game, e.g. Grand Theft Auto VI | GTA 6
    {stream_url}  the original stream's link (without a start time)
    {hashtags}    #streamer #game #streamergame, the account set's own tags, then HASHTAGS

A line whose placeholder has no value (say the game is unknown) is left out.

Per video, the handle and the game are looked up once and cached in
work/_meta/<video id>.json: the handle with yt-dlp, the game by asking the
local Ollama model (OLLAMA_MODEL) to read the stream's title and description.
"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from pathlib import Path

from .common import WORK, env

YOUTUBE_TEMPLATE = """{title}

🎮 Game: {game}
🎥 Dari live {channel} ({handle})
▶️ Momen lengkapnya di sini: {stream_url}

Menurut kalian gimana? Tulis di kolom komentar 👇
Subscribe buat momen {channel} lainnya tiap hari!

Semua gameplay dan suara milik {channel}. Channel ini cuma memotong momen-momen seru untuk hiburan, jadi dukung terus streamer aslinya ya 🙏

{hashtags}
"""

TIKTOK_TEMPLATE = """{title}

Source: {handle} (YouTube)
{hashtags}
"""

MAX_HASHTAGS = 12  # YouTube ignores every hashtag on a video that has more than 15


def _template(name: str, default: str) -> str:
    from .export import ensure_library
    path = ensure_library() / name
    if not path.exists():
        path.write_text(default, encoding="utf-8")
    return path.read_text(encoding="utf-8-sig")


def _fill(template: str, values: dict[str, str]) -> str:
    out = []
    for line in template.splitlines():
        keys = re.findall(r"\{(\w+)\}", line)
        if any(not values.get(k) for k in keys if k in values):
            continue  # e.g. no game found: drop the "Game Title:" line
        out.append(re.sub(r"\{(\w+)\}", lambda m: values.get(m.group(1), m.group(0)), line))
    text = "\n".join(out).strip()
    return re.sub(r"\n{3,}", "\n\n", text)


def _ollama_json(prompt: str) -> dict:
    base = env("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
    body = {"model": env("OLLAMA_MODEL", "gemma4:12b"), "stream": False, "think": False, "format": "json",
            "options": {"temperature": 0}, "messages": [{"role": "user", "content": prompt}]}
    req = urllib.request.Request(f"{base}/api/chat", data=json.dumps(body).encode("utf-8"),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as r:
        reply = json.loads(r.read().decode("utf-8"))
    return json.loads(reply.get("message", {}).get("content") or "{}")


def _detect_game(info: dict) -> dict:
    """{"game": "Grand Theft Auto VI", "short": "GTA 6", "hashtag": "GTAVI"} or {}."""
    prompt = (
        "This is a gaming livestream on YouTube. Which video game is being played?\n"
        f"Title: {info.get('title', '')}\n"
        f"Tags: {', '.join((info.get('tags') or [])[:20])}\n"
        f"Description: {(info.get('description') or '')[:1500]}\n\n"
        "Trust the title and tags over your own knowledge: games newer than what you know "
        "exist (for example 'GTA 6' is Grand Theft Auto VI, not GTA V). "
        'Answer in JSON: {"game": official full name, '
        '"short": the short name exactly as the title writes it (e.g. "GTA 6"), or the same as game, '
        '"hashtag": one word without # or spaces for hashtags, e.g. GTAVI}. '
        'If it is not a game or you cannot tell, answer {"game": ""}.'
    )
    try:
        ans = _ollama_json(prompt)
    except (urllib.error.URLError, OSError, ValueError) as e:
        print(f"[describe] couldn't ask Ollama for the game ({e}); leaving it out")
        return {}
    game = str(ans.get("game") or "").strip()
    if not game:
        return {}
    tag = re.sub(r"[^A-Za-z0-9]", "", str(ans.get("hashtag") or ans.get("short") or game))
    return {"game": game, "short": str(ans.get("short") or "").strip(), "hashtag": tag[:30]}


def video_details(video_id: str) -> dict:
    """Streamer handle, channel and game of a source video, cached per video."""
    cache = WORK / "_meta" / f"{video_id}.json"
    if cache.exists():
        return json.loads(cache.read_text(encoding="utf-8"))
    from .fetch import probe
    info = probe(f"https://www.youtube.com/watch?v={video_id}")
    handle = info.get("uploader_id") or ""
    if handle and not handle.startswith("@"):
        handle = ""  # an old-style channel id, not a handle
    details = {
        "handle": handle or info.get("channel") or info.get("uploader") or "",
        "channel": info.get("channel") or info.get("uploader") or "",
        **_detect_game(info),
    }
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(details, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[describe] {video_id}: {details.get('handle')} · {details.get('game') or 'game unknown'}")
    return details


def _tag(text: str) -> str:
    word = re.sub(r"[^\w]", "", text, flags=re.UNICODE)
    return f"#{word}" if word else ""


def hashtags(details: dict, brand_tags: list[str]) -> list[str]:
    handle_word = details.get("handle", "").lstrip("@").lower()
    first_name = (details.get("channel") or handle_word).split()[0].lower() if (details.get("channel") or handle_word) else ""
    game = details.get("hashtag", "")
    tags = [_tag(handle_word), _tag(game), _tag(first_name + game) if first_name and game else ""]
    tags += [t if t.startswith("#") else _tag(t) for t in brand_tags]
    tags += env("HASHTAGS", "").split()
    seen, out = set(), []
    for t in tags:
        if t and t.lower() not in seen:
            seen.add(t.lower())
            out.append(t)
    return out[:MAX_HASHTAGS]


def post_text(platform: str, clip_id: str, title: str, stream_url: str, brand_tags: list[str]) -> str:
    """The text for one post: platform "youtube" gets the description template,
    everything else (TikTok, Instagram) the shorter caption template."""
    video_id = clip_id.split("@")[0]
    try:
        details = video_details(video_id)
    except Exception as e:  # noqa: BLE001  offline or the video is gone: still post
        print(f"[describe] couldn't look up {video_id} ({e})")
        details = {}
    game = details.get("game", "")
    short = details.get("short", "")
    if game and short and short.lower() not in game.lower():
        game = f"{game} | {short}"
    # the stream's plain link, without the "&t=358s" jump to the clip's moment
    plain_url = re.sub(r"[?&]t=\d+s?(?=&|$)", "", stream_url or "").rstrip("?&")
    values = {"title": title, "handle": details.get("handle", ""), "channel": details.get("channel", ""),
              "game": game, "stream_url": plain_url,
              "hashtags": " ".join(hashtags(details, brand_tags))}
    if platform == "youtube":
        return _fill(_template("youtube_description.txt", YOUTUBE_TEMPLATE), values)
    return _fill(_template("tiktok_caption.txt", TIKTOK_TEMPLATE), values)
