"""Captions in the language you choose (CAPTION_LANG, default English).

The clip's caption words are grouped into sentences (end punctuation, a pause, a
new speaker; for Japanese/Chinese a speaker change mid-sentence is detection
flicker and doesn't split it), a line speech recognition repeated is dropped, and
the lines go to the local Ollama model together with the stream's title and who
says each line, so it can work out misheard words, left-out subjects and
fragments and write fluent captions. The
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
    "You translate the captions of a live stream into {lang}. The input is automatic speech "
    "recognition: consecutive lines of a conversation, each with who says it, so it can contain "
    "misheard words and broken-off fragments. Use the stream's title and the lines around each "
    "line to understand what is really being said, then write what that person means as fluent, "
    "grammatical, natural spoken {lang}, the way a good fan subtitler would: casual, keeping the "
    "tone, jokes and slang. Languages like Japanese leave out who is doing what; work it out from "
    "the speaker and the context. Keep names, nicknames (like -chan), game terms and exclamations "
    "as people would say them. A line that's only a filler sound stays a short filler (Ah, Huh?). "
    "If a line is already in {lang}, return it unchanged. Never add notes or explanations. Reply "
    'as JSON: {{"lines": [...]}} with exactly one translated line per input line, in the same '
    "order, each translating only its own line.")


def target() -> str:
    """The caption language code, or "" to keep the spoken language."""
    lang = (env("CAPTION_LANG", "en") or "").strip().lower()
    return "" if lang in ("", "source", "original") else lang


def translation_model() -> str:
    """Caption model; other Ollama tasks keep using OLLAMA_MODEL."""
    return ((env("TRANSLATE_MODEL") or "").strip()
            or (env("OLLAMA_MODEL") or "").strip()
            or "gemma4:12b")


def _fragment(run: list) -> bool:
    """A few Japanese/Chinese characters: part of a word, not a line of its own."""
    from .captions import is_cjk, join_words
    text = join_words([w.text for w in run])
    return is_cjk(text) and len(re.sub(r"[\W_]", "", text)) < 4


def sentences(words: list) -> list[list]:
    """Runs of caption words to translate as one line each: broken at end
    punctuation, a pause, or a new speaker. Japanese/Chinese captions have a word
    per character, and the speaker detection can flicker inside a word; a speaker
    change that leaves only a few characters on one side doesn't break the line
    (the line takes the voice that says most of it)."""
    from .captions import is_cjk
    groups, cur = [], []
    for w in words:
        limit = MAX_WORDS * 3 if is_cjk(w.text) else MAX_WORDS
        if cur and (w.start - cur[-1].end > PAUSE or len(cur) >= limit or w.streamer != cur[-1].streamer):
            groups.append(cur)
            cur = []
        cur.append(w)
        if re.search(r"[.?!…。！？]$", w.text):
            groups.append(cur)
            cur = []
    if cur:
        groups.append(cur)
    out = []
    for g in groups:
        runs: list[list] = []
        for w in g:
            same = runs and getattr(w, "voice", None) == getattr(runs[-1][-1], "voice", None)
            # Japanese/Chinese speech runs on without a gap inside a sentence: a voice
            # change there is the detection flickering, not someone else talking
            joined = runs and is_cjk(w.text) and w.start - runs[-1][-1].end < .05
            if same or joined:
                runs[-1].append(w)
            else:
                runs.append([w])
        runs = [_one_voice(r) for r in runs]
        while len(runs) > 1 and any(_fragment(r) for r in runs):
            i = next(i for i, r in enumerate(runs) if _fragment(r))
            j = i - 1 if i == len(runs) - 1 or (i > 0 and len(runs[i - 1]) >= len(runs[i + 1])) else i + 1
            lo, hi = min(i, j), max(i, j)
            runs[lo:hi + 1] = [_one_voice(runs[lo] + runs[hi])]
        out += runs
    return out


def _one_voice(run: list) -> list:
    """The run's words, all in the voice that says most of it."""
    from dataclasses import replace
    talk: dict = {}
    for w in run:
        talk[getattr(w, "voice", None)] = talk.get(getattr(w, "voice", None), 0) + w.end - w.start + .01
    voice = max(talk, key=talk.get)
    return [w if getattr(w, "voice", None) == voice else replace(w, voice=voice) for w in run]


def _same(a: str) -> str:
    return re.sub(r"[\W_]", "", a).lower()


def drop_repeats(groups: list[list], lines: list[str]) -> tuple[list, list]:
    """Speech recognition sometimes repeats a line over music or noise ("もう終わった?"
    five times); a line that's the same as one of the three before it is left out."""
    keep_g, keep_l = [], []
    for g, line in zip(groups, lines):
        key = _same(line)
        if len(key) >= 2 and key in [_same(x) for x in keep_l[-3:]]:
            continue
        keep_g.append(g)
        keep_l.append(line)
    return keep_g, keep_l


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


def _ollama(lines: list[str], lang: str, title: str = "", who: list[str] | None = None,
            model: str | None = None) -> list[str]:
    base = env("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
    model = model or translation_model()
    body = {"model": model, "stream": False, "think": False, "format": "json", "keep_alive": 0,
            "options": {"temperature": 0.2},
            "messages": [{"role": "system", "content": SYSTEM.format(lang=lang)},
                         {"role": "user", "content": json.dumps(
                             {"title": title, "lines": [{"speaker": s, "text": t} for s, t in
                                                        zip(who or ["?"] * len(lines), lines)]},
                             ensure_ascii=False)}]}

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
    return [" ".join(str((x.get("text") if isinstance(x, dict) else x) or "").split()) for x in out]


def _valid_translation(source: str, translated: str, lang: str) -> bool:
    """Do not accept empty lines or source script in a Latin-script caption."""
    from .captions import is_cjk
    return (isinstance(translated, str) and bool(translated.strip())
            and (lang.lower() in ("ja", "zh", "ko", "japanese", "chinese (simplified)", "korean")
                 or not is_cjk(translated)))


def _translate_lines(lines: list[str], lang: str, title: str, who: list[str],
                     model: str, log=print) -> list[str]:
    """Keep context in the first request, then repair only rejected lines.

    A wrong line count cannot be mapped safely to its source. Split that batch
    until each response has an unambiguous source line.
    """
    def attempt(src: list[str], speakers: list[str]) -> list[str]:
        try:
            reply = _ollama(src, lang, title, speakers, model=model)
            if len(reply) != len(src):
                raise RuntimeError("the model returned a different number of lines")
        except Exception as exc:
            if len(src) == 1:
                for _ in range(2):
                    try:
                        retry = _ollama(src, lang, title, speakers, model=model)
                        if len(retry) == 1 and _valid_translation(src[0], retry[0], lang):
                            return retry
                    except Exception:
                        pass
                raise RuntimeError(f"line could not be translated: {exc}") from exc
            log(f"[captions] translation batch failed ({exc}); retrying {len(src)} lines in smaller batches")
            mid = len(src) // 2
            return attempt(src[:mid], speakers[:mid]) + attempt(src[mid:], speakers[mid:])
        bad = [i for i, text in enumerate(reply)
               if not _valid_translation(src[i], text, lang)]
        for i in bad:
            log(f"[captions] translation line {i + 1}/{len(src)} was empty or in the wrong script; retrying")
            fixed = None
            for _ in range(2):
                try:
                    candidate = _ollama([src[i]], lang, title, [speakers[i]], model=model)
                    if len(candidate) == 1 and _valid_translation(src[i], candidate[0], lang):
                        fixed = candidate[0]
                        break
                except Exception:
                    pass
            if fixed is None:
                raise RuntimeError(f"line {i + 1}/{len(src)} stayed empty or in the wrong script")
            reply[i] = fixed
        return reply

    return attempt(lines, who)


def translate_words(words: list, lang: str | None = None, log=print, title: str = "",
                    names: dict | None = None) -> list:
    """The caption words in `lang` (default CAPTION_LANG). title: the stream's title
    and names: {voice: speaker name}, for context. Wrong-script output is
    retried; a clip fails clearly if Japanese cannot be translated to a
    non-CJK target rather than burning captions in the wrong language."""
    lang = target() if lang is None else lang
    if not lang or not words:
        return words
    name = LANGUAGES.get(lang, lang)
    groups = sentences(words)
    from .captions import join_words
    lines = [join_words([w.text for w in g]) for g in groups]
    groups, lines = drop_repeats(groups, lines)
    if not lines:
        return words
    names = names or {}
    letters: dict = {}
    who = [names.get(getattr(g[0], "voice", None)) or
           f"Person {letters.setdefault(getattr(g[0], 'voice', None), chr(65 + len(letters)))}" for g in groups]
    model = translation_model()
    key = hashlib.sha1(json.dumps([lang, lines, title, who, SYSTEM, model], ensure_ascii=False)
                       .encode("utf-8")).hexdigest()[:20]
    cache = WORK / "_translate" / f"{key}.json"
    try:
        done = json.loads(cache.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        done = None
    if not isinstance(done, list) or len(done) != len(lines) or any(
            not _valid_translation(src, dst, lang) for src, dst in zip(lines, done)):
        if done is not None:
            log("[captions] rejecting incomplete or wrong-language translation cache")
        done = None
    if done is None:
        try:
            done = _translate_lines(lines, name, title, who, model, log)
        except Exception as e:  # noqa: BLE001  Ollama off, model missing, bad reply
            log(f"[captions] couldn't translate the captions to {name} ({e})")
            from .captions import is_cjk
            if lang not in ("ja", "zh", "ko") and any(is_cjk(line) for line in lines):
                raise RuntimeError(f"{name} captions would contain untranslated Japanese/Chinese text; "
                                   "clip was not rendered") from e
            log("[captions] keeping captions as spoken")
            return words
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(done, ensure_ascii=False), encoding="utf-8")
    log(f"[captions] captions in {name} ({len(lines)} lines)")
    out = []
    for group, text in zip(groups, done):
        out += spread(group, text) or group
    return out
