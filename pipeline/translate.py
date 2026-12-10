"""Captions in the language you choose (CAPTION_LANG, default English).

The clip's caption words are grouped into sentences (end punctuation, a pause, a
new speaker), each sentence is translated by the local Ollama model, and the
translated words are spread over the sentence's original time in proportion to
their length, so the captions still follow the speech. A sentence already in the
chosen language comes back unchanged. Results are cached in work/_translate.
CAPTION_LANG empty or "source" keeps the words as spoken.
"""
from __future__ import annotations

import hashlib
import json
import re
import urllib.error
import urllib.request

from .common import WORK, env

LANGUAGES = {"en": "English", "id": "Indonesian", "ms": "Malay", "es": "Spanish", "pt": "Portuguese",
             "fr": "French", "de": "German", "it": "Italian", "nl": "Dutch", "ru": "Russian",
             "ar": "Arabic", "hi": "Hindi", "th": "Thai", "vi": "Vietnamese", "tl": "Filipino",
             "ja": "Japanese", "ko": "Korean", "zh": "Chinese (Simplified)", "tr": "Turkish"}
PAUSE = 0.8      # seconds of silence that end a sentence
MAX_WORDS = 25   # a run-on stretch without punctuation is cut here
SYSTEM = (
    "You translate video captions. Translate every line into {lang}: natural, casual spoken "
    "{lang} that fits on-screen captions, keeping the meaning, tone, jokes and slang (use {lang} "
    "slang where it fits). Keep names, game terms and exclamations people would say as-is. If a "
    "line is already in {lang}, return it unchanged. Never add notes or explanations. Reply as "
    'JSON: {{"lines": [...]}} with exactly one translated line per input line, in the same order.')


def target() -> str:
    """The caption language code, or "" to keep the spoken language."""
    lang = (env("CAPTION_LANG", "en") or "").strip().lower()
    return "" if lang in ("", "source", "original") else lang


def sentences(words: list) -> list[list]:
    """Runs of caption words to translate as one line each."""
    groups, cur = [], []
    for w in words:
        if cur and (w.start - cur[-1].end > PAUSE or len(cur) >= MAX_WORDS
                    or getattr(w, "voice", None) != getattr(cur[-1], "voice", None)
                    or w.streamer != cur[-1].streamer):
            groups.append(cur)
            cur = []
        cur.append(w)
        if re.search(r"[.?!…。！？]$", w.text):
            groups.append(cur)
            cur = []
    if cur:
        groups.append(cur)
    return groups


def spread(group: list, text: str) -> list:
    """The translated line's words over the group's time, by length."""
    from dataclasses import replace
    from .captions import is_cjk
    parts = text.split()
    if len(parts) == 1 and is_cjk(text):  # Japanese/Chinese has no spaces: short pieces instead
        parts = [text[i:i + 4] for i in range(0, len(text), 4)]
    if not parts:
        return []
    start, end = group[0].start, group[-1].end
    weights = [len(p) + 2 for p in parts]
    total, at, out = sum(weights), start, []
    for part, weight in zip(parts, weights):
        length = (end - start) * weight / total
        out.append(replace(group[0], text=part, start=round(at, 3), end=round(at + length, 3)))
        at += length
    return out


def _ollama(lines: list[str], lang: str) -> list[str]:
    base = env("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
    model = env("OLLAMA_MODEL", "gemma4:12b")
    body = {"model": model, "stream": False, "think": False, "format": "json", "keep_alive": 0,
            "options": {"temperature": 0.2},
            "messages": [{"role": "system", "content": SYSTEM.format(lang=lang)},
                         {"role": "user", "content": json.dumps({"lines": lines}, ensure_ascii=False)}]}

    def call(payload: dict) -> dict:
        req = urllib.request.Request(f"{base}/api/chat", data=json.dumps(payload).encode("utf-8"),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=300) as r:
            return json.loads(r.read().decode("utf-8"))

    try:
        reply = call(body)
    except urllib.error.HTTPError as e:
        if e.code != 400:
            raise
        body.pop("think")  # a model without the thinking setting
        reply = call(body)
    out = json.loads(reply.get("message", {}).get("content", "") or "{}").get("lines")
    if not isinstance(out, list) or len(out) != len(lines):
        raise RuntimeError("the model returned a different number of lines")
    return [" ".join(str(x).split()) for x in out]


def translate_words(words: list, lang: str | None = None, log=print) -> list:
    """The caption words in `lang` (default CAPTION_LANG). On any problem the
    original words are kept, with a warning: a clip never fails over its captions."""
    lang = target() if lang is None else lang
    if not lang or not words:
        return words
    name = LANGUAGES.get(lang, lang)
    groups = sentences(words)
    from .captions import join_words
    lines = [join_words([w.text for w in g]) for g in groups]
    key = hashlib.sha1(json.dumps([lang, lines], ensure_ascii=False).encode("utf-8")).hexdigest()[:20]
    cache = WORK / "_translate" / f"{key}.json"
    try:
        done = json.loads(cache.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        done = None
    if not done:
        try:
            done = _ollama(lines, name)
        except Exception as e:  # noqa: BLE001  Ollama off, model missing, bad reply
            log(f"[captions] couldn't translate the captions to {name} ({e}); keeping them as spoken")
            return words
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(done, ensure_ascii=False), encoding="utf-8")
    log(f"[captions] captions in {name} ({len(lines)} lines)")
    out = []
    for group, text in zip(groups, done):
        out += spread(group, text) or group
    return out
