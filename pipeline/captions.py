"""Burned-in, word-by-word captions (the "short-form" style).

Uses the word timestamps WhisperX already produced during transcription, so
no second speech-to-text pass is needed:

  1. words inside the clip are shifted so the clip starts at 0s
  2. grouped into chunks of N words (CAPTION_WORDS, default 3)
  3. each word gets its own subtitle event that shows the whole chunk with the
     spoken word highlighted
  4. written as an .ass subtitle file and burned in with ffmpeg (libass),
     scaling the video to 1080x1920 at the same time
"""
from __future__ import annotations

import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .common import env

W, H = 1080, 1920  # final output size for Shorts / TikTok / Reels

# LAYOUT (or the app's "Format"): (label in the app, width, height)
LAYOUTS = {
    "split": ("Vertical · gameplay on top, facecam below", 1080, 1920),
    "split-top": ("Vertical · facecam on top, gameplay below", 1080, 1920),
    "blur": ("Vertical · whole frame on a blurred background", 1080, 1920),
    "center": ("Vertical · gameplay only (centre crop)", 1080, 1920),
    "landscape": ("Landscape 16:9 · the original frame", 1920, 1080),
    "square": ("Square 1:1 · whole frame on a blurred background", 1080, 1080),
    "track": ("Vertical · follow the speaker's face (podcasts)", 1080, 1920),
}


def frame(layout: str = "split") -> dict:
    """Where things go in a layout's frame: size, captions (distance up from the
    bottom), the title's centre, the other voices' lines (down from the top).
    CAPTION_MARGIN_V / TITLE_POS_Y / CAPTION_SIZE from .env apply to the
    gameplay-on-top layouts they were made for; the others are placed to fit."""
    _, w, h = LAYOUTS.get(layout, LAYOUTS["split"])
    size = int(env("CAPTION_SIZE", "88"))
    f = {"w": w, "h": h, "size": size, "margin_v": int(env("CAPTION_MARGIN_V", "560")),
         "title_y": int(env("TITLE_POS_Y", "480")), "title_max_w": float(env("TITLE_MAX_WIDTH", "860")),
         "game_margin": int(env("CAPTION_GAME_MARGIN_V", "200")), "max_chars": int(env("CAPTION_MAX_CHARS", "18"))}
    split_top = int(env("SPLIT_TOP_HEIGHT", "1200"))
    if layout == "split-top":  # facecam panel on top: captions on the seam, title over the gameplay
        cam = H - split_top
        f.update(margin_v=H - cam - 60, title_y=cam + split_top // 2, game_margin=cam + 140)
    elif layout == "blur":  # the 16:9 picture sits in the middle (608 px tall): title above, captions below
        f.update(margin_v=500, title_y=380, game_margin=120)
    elif layout == "landscape":
        f.update(size=round(size * .8), margin_v=70, title_y=170, title_max_w=1500.0, game_margin=40, max_chars=32)
    elif layout == "square":  # 16:9 picture from y=236 to 844
        f.update(size=round(size * .8), margin_v=50, title_y=130, title_max_w=960.0, game_margin=20, max_chars=24)
    return f


def frame_of_size(width: int, height: int) -> str:
    """The layout whose frame shape a finished clip has (for covers)."""
    return "landscape" if width > height * 1.2 else "square" if width >= height * .9 else "split"


@dataclass
class Word:
    text: str
    start: float
    end: float
    streamer: bool = True  # False: game/video voice (see speakers.py)
    voice: str | None = None  # who's speaking (CAPTION_SPEAKERS=voices): "streamer" or a diarization label


# CAPTION_SPEAKERS=voices: each voice's captions in its own color, in the order the
# voices first speak in a clip (the streamer, when known, always takes the first)
VOICE_COLORS = ["#FFD700", "#4FC3F7", "#FF6B9A", "#7CFC5A", "#FFA040", "#C792EA"]


def voice_colors() -> list[str]:
    raw = [c.strip() for c in env("CAPTION_VOICE_COLORS", "").split(",") if c.strip()]
    good = [c if c.startswith("#") else f"#{c}" for c in raw
            if re.fullmatch(r"#?[0-9A-Fa-f]{6}", c)]
    return good or VOICE_COLORS


def voice_order(words: list[Word]) -> list[str]:
    """The clip's voices, the streamer first, then in the order they first speak."""
    order = [w.voice for w in words if w.voice]
    order = list(dict.fromkeys(order))
    if "streamer" in order:
        order.remove("streamer")
        order.insert(0, "streamer")
    return order


def smooth_voices(words: list[Word], min_seconds: float = 0.7) -> list[Word]:
    """A word or two given to another voice in the middle of someone's line (a tiny
    overlapping turn) goes to the voice around it, so lines don't flicker between
    caption rows."""
    runs: list[list[Word]] = []
    for w in words:
        if runs and runs[-1][0].voice == w.voice:
            runs[-1].append(w)
        else:
            runs.append([w])
    for i, run in enumerate(runs):
        short = len(run) <= 2 and run[-1].end - run[0].start < min_seconds
        if short and 0 < i < len(runs) - 1 and runs[i - 1][0].voice == runs[i + 1][0].voice:
            for w in run:
                w.voice = runs[i - 1][0].voice
    return words


def words_in_range(transcription_words, clip_start: float, clip_end: float,
                   is_streamer=None, voice_of=None) -> list[Word]:
    """Pick words overlapping the clip and make their times clip-relative.

    `transcription_words` are ClipsAI Word objects (text, start_time, end_time).
    Words WhisperX could not align (no timestamps) are attached to the previous word.
    `is_streamer(start, end)` (section times) marks who said each word;
    `voice_of(start, end)` labels whose voice it is (CAPTION_SPEAKERS=voices).
    """
    out: list[Word] = []
    for w in transcription_words:
        text = (w.text or "").strip()
        if not text:
            continue
        s, e = w.start_time, w.end_time
        if s is None or e is None:
            if out:
                out[-1].text += " " + text
            continue
        s, e = float(s), float(e)
        if e <= clip_start or s >= clip_end:
            continue
        out.append(Word(text, max(0.0, s - clip_start), min(clip_end, e) - clip_start,
                        is_streamer(s, e) if is_streamer else True,
                        voice_of(s, e) if voice_of else None))
    return drop_repeats(out)


def snap_to_speech(words: list[Word], turns: list, max_lag: float = 1.5) -> list[Word]:
    """Move a new utterance to its detected speech onset when ASR starts late.

    Diarization turns provide independent audio timing. A word after a pause
    or a new voice can start an utterance; continuous speech retains its ASR
    word spacing. The original objects are left intact for other render paths.
    """
    from dataclasses import replace
    if not words or not turns:
        return words
    onsets = sorted(float(t[0]) for t in turns if float(t[1]) - float(t[0]) >= .25)
    out = []
    shift = 0.0
    for i, w in enumerate(words):
        gap = w.start - words[i - 1].end if i else 0.0
        new_voice = bool(i and w.voice and words[i - 1].voice
                         and w.voice != words[i - 1].voice and gap >= .1)
        if i == 0 or gap >= .6 or new_voice:
            earliest = (out[-1].end + .1) if out and not new_voice else 0.0
            candidates = [s for s in onsets if earliest <= s < w.start - .15
                          and w.start - s <= max_lag]
            shift = w.start - max(candidates) if candidates else 0.0
        out.append(replace(w, start=max(0.0, round(w.start - shift, 3)),
                           end=max(0.05, round(w.end - shift, 3))))
    return out


def lead_words(words: list[Word], seconds: float) -> list[Word]:
    """Show each caption slightly before its ASR timestamp without dropping cut-edge words."""
    from dataclasses import replace
    return [replace(w, start=max(0.0, round(w.start - seconds, 3)),
                    end=max(.05, round(w.end - seconds, 3))) for w in words]


def _norm(text: str) -> str:
    return re.sub(r"[^\w-]", "", text.lower())


def drop_repeats(words: list, max_run: int | None = None) -> list:
    """Remove Whisper repetition loops ("berhenti berhenti berhenti ..."): keep at
    most `max_run` identical words in a row. Works on Word objects or strings."""
    max_run = max_run or int(env("CAPTION_MAX_REPEAT", "2"))
    out, run, prev = [], 0, None
    for w in words:
        key = _norm(w if isinstance(w, str) else w.text)
        run = run + 1 if key and key == prev else 1
        prev = key
        if run <= max_run:
            out.append(w)
    return out


def clean_text(text: str) -> str:
    """Same repetition clean-up for the clip's transcript/caption text."""
    return " ".join(drop_repeats(text.split()))


# Japanese and Chinese are written without spaces, and their "words" from the
# speech models are often single characters: they're joined without spaces and
# measured as full-width (two Latin characters each).
# hiragana + katakana, CJK ideographs, compatibility ideographs, half-width katakana
_CJK = re.compile(r"[぀-ヿ㐀-鿿豈-﫿ｦ-ﾟ]")


def is_cjk(text: str) -> bool:
    return bool(_CJK.search(text))


def join_words(texts: list[str], plain: list[str] | None = None) -> str:
    """Words joined for display: no space next to a Japanese/Chinese word.
    `plain` is the words without formatting tags, when `texts` has them."""
    plain = plain or texts
    out = ""
    for i, t in enumerate(texts):
        if i and not (is_cjk(plain[i - 1]) or is_cjk(plain[i])):
            out += " "
        out += t
    return out


def caption_words(transcription) -> list:
    """The transcript's words for captions. Japanese/Chinese text has no spaces, so
    the transcript has it as one long "word": it's rebuilt from the per-character
    timings instead, one character per word (runs of digits or Latin letters stay
    together, punctuation goes with the character before it)."""
    words = transcription.words
    if not any(is_cjk(w.text or "") and len((w.text or "").strip()) > 12 for w in words):
        return words
    from types import SimpleNamespace
    out, gap = [], True
    for c in transcription.get_char_info():
        ch = c.get("char") or ""
        if not ch.strip():
            gap = True
            continue
        start, end = c.get("start_time"), c.get("end_time")
        punct = not ch.isalnum() and not is_cjk(ch)
        last = out[-1].text[-1] if out else ""
        latin_run = out and not gap and not is_cjk(ch) and last.isalnum() and not is_cjk(last)
        if out and (punct or latin_run):
            out[-1].text += ch
            if end is not None:
                out[-1].end_time = end
        else:
            out.append(SimpleNamespace(text=ch, start_time=start, end_time=end))
        gap = False
    return out


def _width(text: str) -> int:
    return sum(2 if _CJK.match(ch) else 1 for ch in text)


def _chunks(words: list[Word], per_chunk: int, max_chars: int) -> list[list[Word]]:
    """Group words for on-screen captions: at most `per_chunk` words and
    `max_chars` characters, so long words don't wrap onto 2-3 lines. A pause
    (e.g. where game dialogue was left out) starts a new group. Japanese/Chinese
    groups go by width only (their words are often single characters)."""
    chunks, cur = [], []
    for w in words:
        width = _width(join_words([x.text for x in cur] + [w.text]))
        latin = sum(1 for x in cur if not is_cjk(x.text))
        # a new sentence starts a new caption ("DAMMIT!" / "YOU DIDN'T…", not both at once)
        sentence_end = cur and re.search(r"[.!?。！？…]$", cur[-1].text)
        if cur and (latin >= per_chunk or width > max_chars or w.start - cur[-1].end > 1.0 or sentence_end):
            chunks.append(cur)
            cur = []
        cur.append(w)
    if cur:
        chunks.append(cur)
    return chunks


def _ts(t: float) -> str:
    """ASS timestamp H:MM:SS.cc"""
    cs = max(0, round(t * 100))
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _esc(text: str) -> str:
    return text.replace("\\", "").replace("{", "(").replace("}", ")")


def _ass_color(hex_rgb: str) -> str:
    """'#FFD700' -> ASS '&H0000D7FF' (ASS is BGR)."""
    h = hex_rgb.lstrip("#")
    r, g, b = h[0:2], h[2:4], h[4:6]
    return f"&H00{b}{g}{r}".upper()


def _game_lines(words: list[Word], max_chars: int) -> list[list[Word]]:
    """Group other voices' words into subtitle lines: break on a pause, at the end
    of a sentence, or when the line gets too long."""
    lines, cur = [], []
    for w in words:
        if cur and (w.start - cur[-1].end > 0.8
                    or sum(len(x.text) + 1 for x in cur) + len(w.text) > max_chars):
            lines.append(cur)
            cur = []
        cur.append(w)
        if w.text.endswith((".", "?", "!")) and sum(len(x.text) + 1 for x in cur) > max_chars // 2:
            lines.append(cur)
            cur = []
    if cur:
        lines.append(cur)
    return lines


# --- titles: each line in its own rounded "pill", TikTok-style ---------------
# TITLE_FONT picks a font from TITLE_FONTS (or names any installed font);
# TITLE_BACKGROUND picks from TITLE_BACKGROUNDS. Lines are measured with the
# font's file (TITLE_FONT_FILE for a font not listed) so the pills fit them.

# key: (label in the app, font name for libass, bold, font file, size scale)
TITLE_FONTS = {
    "segoe": ("Segoe UI Black · clean", "Segoe UI Black", False, "seguibl.ttf", 1.0),
    "arial": ("Arial Black · heavy", "Arial Black", False, "ariblk.ttf", 1.0),
    "impact": ("Impact · meme", "Impact", False, "impact.ttf", 1.12),
    "franklin": ("Franklin Gothic · news", "Franklin Gothic Medium", False, "framd.ttf", 1.08),
    "trebuchet": ("Trebuchet · friendly", "Trebuchet MS", True, "trebucbd.ttf", 1.0),
    "georgia": ("Georgia · serif", "Georgia", True, "georgiab.ttf", 1.0),
    "consolas": ("Consolas · gamer", "Consolas", True, "consolab.ttf", 1.0),
    "comic": ("Comic Sans · playful", "Comic Sans MS", True, "comicbd.ttf", .96),
    "print": ("Segoe Print · handwritten", "Segoe Print", True, "segoeprb.ttf", 1.3),
    "inkfree": ("Ink Free · marker", "Ink Free", False, "Inkfree.ttf", 1.2),
}
# key: (label in the app, pill colour or None for no background, text colour, pill opacity 0-255)
TITLE_BACKGROUNDS = {
    "white": ("White pill", "#FFFFFF", "#111111", 0),
    "dark": ("Dark pill", "#121212", "#FFFFFF", 0x30),
    "yellow": ("Yellow pill", "#FFD21F", "#111111", 0),
    "red": ("Red pill", "#E5352B", "#FFFFFF", 0),
    "none": ("None · white text, outlined", None, "#FFFFFF", 0),
    "none-yellow": ("None · yellow text, outlined", None, "#FFD21F", 0),
}
TITLE_DESIGNS = {
    "headline": "Headline card · neon frame",
    "pills": "Separate rounded lines",
    "plain": "Text only",
    "meme": "Meme punch · bold outline",
    "marker": "Marker swipe · highlighted lines",
    "duotone": "Two tone · alternating color",
    "news": "Breaking news · tag banner",
    "comic": "Comic bubble · speech tail",
    "glow": "Neon glow · soft light",
}


def _font_entry() -> tuple[str, bool, str, float]:
    """(libass font name, bold, font file name, size scale) for TITLE_FONT."""
    want = env("TITLE_FONT", "segoe")
    for key, (_, name, bold, file, scale) in TITLE_FONTS.items():
        if want.lower() in (key, name.lower()):
            return name, bold, file, scale
    return want, False, "", 1.0  # any other installed font, by name


def _background() -> tuple[str | None, str, int]:
    return TITLE_BACKGROUNDS.get(env("TITLE_BACKGROUND", "white"), TITLE_BACKGROUNDS["white"])[1:]


def _title_font() -> tuple[str, int]:
    name, _, _, scale = _font_entry()
    return name, round(int(env("TITLE_SIZE", "72")) * scale)


def _measure():
    """A function text -> width in pixels at the title size, as libass draws it."""
    _, size = _title_font()
    path = env("TITLE_FONT_FILE", "")
    if not path:
        name = _font_entry()[2]
        windir = Path(env("WINDIR", "C:/Windows")) / "Fonts"
        local = Path(env("LOCALAPPDATA", "")) / "Microsoft/Windows/Fonts"
        for d in (windir, local, Path("/Library/Fonts"), Path("/System/Library/Fonts/Supplemental")):
            if name and (d / name).exists():
                path = str(d / name)
                break
    try:
        from PIL import ImageFont
        # libass makes the font's Windows line height (OS/2 winAscent+winDescent)
        # equal the font size; Pillow's size is the em square
        try:
            from fontTools.ttLib import TTFont
            t = TTFont(path, lazy=True)
            ratio = (t["OS/2"].usWinAscent + t["OS/2"].usWinDescent) / t["head"].unitsPerEm
        except Exception:
            asc, desc = ImageFont.truetype(path, size).getmetrics()
            ratio = (asc + desc) / size
        f = ImageFont.truetype(path, max(1, round(size / ratio)))
        return lambda t: f.getlength(t)
    except Exception:
        return lambda t: len(t) * size * 0.6  # no font file: a fair guess


def _greedy(words: list[str], width, max_w: float) -> list[str]:
    lines, cur = [], ""
    for word in words:
        trial = f"{cur} {word}".strip()
        if cur and width(trial) > max_w:
            lines.append(cur)
            cur = word
        else:
            cur = trial
    return lines + [cur] if cur else lines


def _wrap(text: str, width, max_w: float) -> list[str]:
    """Lines no wider than max_w, as even as possible (no lone last word):
    the narrowest width that still needs no more lines than max_w does."""
    words = text.split()
    n = len(_greedy(words, width, max_w))
    lo, hi = max(width(w) for w in words) if words else 0, max_w
    for _ in range(14):
        mid = (lo + hi) / 2
        if len(_greedy(words, width, mid)) <= n:
            hi = mid
        else:
            lo = mid
    return _greedy(words, width, hi)


def _pill(w: float, h: float, r: float) -> str:
    """ASS drawing of a w x h rectangle with rounded corners of radius r."""
    k = r * 0.5523  # bezier handle for a quarter circle
    n = lambda v: f"{v:.0f}"
    return (f"m {n(r)} 0 l {n(w - r)} 0 b {n(w - r + k)} 0 {n(w)} {n(r - k)} {n(w)} {n(r)} "
            f"l {n(w)} {n(h - r)} b {n(w)} {n(h - r + k)} {n(w - r + k)} {n(h)} {n(w - r)} {n(h)} "
            f"l {n(r)} {n(h)} b {n(r - k)} {n(h)} 0 {n(h - r + k)} 0 {n(h - r)} "
            f"l 0 {n(r)} b 0 {n(r - k)} {n(r - k)} 0 {n(r)} 0")


def title_style() -> str:
    """ASS style for a title's text (the pills behind it are drawings).
    Without a background the text gets a thick dark outline and a shadow."""
    font, size = _title_font()
    bold = "-1" if _font_entry()[1] else "0"
    pill, text, _ = _background()
    if env("TITLE_DESIGN", "headline") == "plain":
        pill = None
    color = _ass_color(text)
    outline, shadow = ("0", "0") if pill else (str(round(size * .09)), "3")
    return (f"Style: Title,{font},{size},{color},{color},&H00000000,&H80000000,"
            f"{bold},0,0,0,100,100,0,0,1,{outline},{shadow},5,0,0,0,1")


def _new_title_dialogue(text: str, start: float, seconds: float, layout: str, design: str) -> str:
    """Compact opening title treatments; all use the layout's safe title centre."""
    f = frame(layout)
    W, y = f["w"], f["title_y"]
    _, base_size = _title_font()
    measure = _measure()
    raw = " ".join(text.split()) or " "
    if design == "meme" and not is_cjk(raw):
        raw = raw.upper()
    # CJK text has no spaces. Break its runs at characters, while keeping Latin words.
    tokens = re.findall(r"[\u3000-\u9fff\uf900-\ufaff\uac00-\ud7af]|[^\s\u3000-\u9fff\uf900-\ufaff\uac00-\ud7af]+", raw)
    cjk = bool(re.search(r"[\u3000-\u9fff\uf900-\ufaff\uac00-\ud7af]", raw))
    font_tag = ""
    if cjk:
        # Segoe UI Black has no CJK glyphs. Match the caption font and measure
        # that font so Japanese/Chinese titles wrap before libass draws them.
        font_tag = f"\\fn{env('CAPTION_CJK_FONT', 'Yu Gothic UI Bold')}\\b1"
        try:
            from PIL import ImageFont
            cjk_font = ImageFont.truetype("C:/Windows/Fonts/YuGothB.ttc", base_size, index=1)
            measure = cjk_font.getlength
        except Exception:
            measure = lambda value: len(value) * base_size
    # These are opening headlines, not caption-sized labels. The wider layout
    # gets a larger type size as well as a narrower line measure for two rows.
    target_size = round(base_size * (1.65 if W <= 1080 else 1.85))
    max_w = min(f["title_max_w"], W * (.77 if W <= 1080 else .64))
    size = target_size
    for _ in range(8):
        scale = size / base_size
        # Split a single oversized Latin token too; _wrap only splits at spaces.
        fit_tokens = []
        for token in tokens:
            if measure(token) * scale <= max_w:
                fit_tokens.append(token)
                continue
            part = ""
            for char in token:
                if part and measure(part + char) * scale > max_w:
                    fit_tokens.append(part)
                    part = ""
                part += char
            if part:
                fit_tokens.append(part)
        if cjk:
            rows, row = [], ""
            for token in fit_tokens:
                join = "" if (not row or re.search(r"[\u3000-\u9fff\uf900-\ufaff\uac00-\ud7af]$", row)
                                 or re.search(r"^[\u3000-\u9fff\uf900-\ufaff\uac00-\ud7af]", token)) else " "
                trial = row + join + token
                if row and measure(trial) * scale > max_w:
                    rows.append(row)
                    row = token
                else:
                    row = trial
            if row:
                rows.append(row)
        else:
            rows = _wrap(" ".join(fit_tokens), lambda s: measure(s) * scale, max_w)
        if len(rows) <= 3 or size <= base_size:
            break
        size = max(base_size, round(size * .88))
    if len(rows) > 3:
        rows = rows[:3]
        last = rows[-1]
        while last and measure(last + "…") * size / base_size > max_w:
            last = last[:-1]
        rows[-1] = last.rstrip() + "…"
    rows = [_esc(row) for row in rows]
    widths = [measure(row) * size / base_size for row in rows]
    fill, user_text, alpha = _background()
    accent = fill if fill in ("#FFD21F", "#E5352B") else "#FFD21F"
    t0, t1 = _ts(start), _ts(start + seconds)
    pop = "\\fscx88\\fscy88\\t(0,200,0.6,\\fscx100\\fscy100)\\fad(150,350)"
    out = []

    def event(layer: int, at: str, body: str) -> None:
        out.append(f"Dialogue: {layer},{t0},{t1},Title,,0,0,0,,{{{at}{pop}}}{body}")

    line_h = round(size * 1.2)
    gap = round(size * .16)
    total_h = len(rows) * line_h + (len(rows) - 1) * gap
    y = max(y, round(total_h / 2 + (size * .8 if design == "news" else size * .25)))
    top = y - total_h / 2
    if design in ("news", "comic"):
        pad = round(size * .32)
        card_w = round(max(widths) + 2 * pad)
        card_h = round(total_h + 2 * pad)
        card_fill = fill or ("#FFFFFF" if design == "comic" else "#171923")
        card_text = user_text if fill else ("#121212" if design == "comic" else "#FFFFFF")
        if design == "news":
            tag_h = round(size * .58)
            tag_fill = "#202020" if card_fill == "#E5352B" else "#E5352B"
            stripe = "#FFD21F" if card_fill == "#E5352B" else accent
            event(2, f"\\an5\\pos({W//2},{y})\\bord0\\shad0\\1c{_ass_color(card_fill)}&\\1a&H{alpha:02X}&\\p1",
                  _pill(card_w, card_h, round(size * .08)))
            event(3, f"\\an7\\pos({(W-card_w)//2},{round(y-card_h/2)})\\bord0\\shad0\\1c{_ass_color(stripe)}&\\p1",
                  f"m 0 0 l {round(size*.12)} 0 {round(size*.12)} {card_h} 0 {card_h}")
            tag_w = round(size * 3.3)
            tag_x = (W - card_w) // 2
            tag_y = round(y - card_h / 2 - tag_h + size * .1)
            event(4, f"\\an7\\pos({tag_x},{tag_y})\\bord0\\shad0\\1c{_ass_color(tag_fill)}&\\p1",
                  f"m 0 0 l {tag_w} 0 {tag_w} {tag_h} 0 {tag_h}")
            event(5, f"\\an5\\pos({tag_x+tag_w//2},{tag_y+tag_h//2})\\fnArial Black\\b1\\fs{round(size*.49)}\\bord0\\shad0\\1c&HFFFFFF&",
                  "BREAKING")
        else:
            event(2, f"\\an5\\pos({W//2},{y})\\bord0\\shad0\\1c&H000000&\\1a&H80&\\blur10\\p1",
                  _pill(card_w + 12, card_h + 12, round(size * .3)))
            event(3, f"\\an5\\pos({W//2},{y})\\bord0\\shad0\\1c{_ass_color(card_fill)}&\\1a&H{alpha:02X}&\\p1",
                  _pill(card_w, card_h, round(size * .3)))
            event(3, f"\\an7\\pos({round(W/2-card_w*.28)},{round(y+card_h/2-3)})\\bord0\\shad0\\1c{_ass_color(card_fill)}&\\p1",
                  f"m 0 0 l {round(size*.55)} 0 0 {round(size*.52)}")
        for i, row in enumerate(rows):
            cy = round(top + i * (line_h + gap) + line_h / 2)
            event(5, f"\\an5\\pos({W//2},{cy}){font_tag}\\fs{size}\\bord{round(size*.025) if design == 'news' else 0}\\shad0\\1c{_ass_color(card_text)}&", row)
        return "\n".join(out)

    for i, row in enumerate(rows):
        cy = round(top + i * (line_h + gap) + line_h / 2)
        at = f"\\an5\\pos({W//2},{cy})\\org({W//2},{y})"
        if design == "marker":
            bar = fill or "#FFD21F"
            bar_w = round(widths[i] + size * .8)
            bar_h = round(size * .98)
            tilt = -2 if i % 2 == 0 else 2
            offset = round(size * (.06 if i % 2 == 0 else -.06))
            bar_at = f"\\an5\\pos({W//2+offset},{cy})\\org({W//2},{y})\\frz{tilt}"
            event(2, bar_at + f"\\bord0\\shad0\\1c{_ass_color(bar)}&\\1a&H{alpha:02X}&\\p1",
                  f"m 0 0 l {bar_w} 0 {bar_w-round(size*.12)} {bar_h} {round(size*.08)} {bar_h}")
            color = user_text if fill else "#151515"
            event(4, at + font_tag + f"\\fs{size}\\bord1\\3c&H161616&\\shad0\\1c{_ass_color(color)}&", row)
        elif design == "meme":
            color = fill if fill in ("#FFD21F", "#E5352B") else "#FFFFFF"
            event(4, at + font_tag + f"\\b1\\fs{size}\\bord{round(size*.16)}\\3c&H080808&\\shad{round(size*.09)}\\4c&H000000&\\1c{_ass_color(color)}&", row)
        elif design == "duotone":
            color = accent if i % 2 else "#FFFFFF"
            event(4, at + font_tag + f"\\fs{size}\\bord{round(size*.1)}\\3c&H101010&\\shad{round(size*.05)}\\4c&H000000&\\1c{_ass_color(color)}&", row)
        else:  # glow
            color = fill if fill in ("#FFD21F", "#E5352B") else "#65E6FF"
            event(2, at + font_tag + f"\\fs{size}\\bord{round(size*.26)}\\blur{round(size*.16)}\\3c{_ass_color(color)}&\\1a&HFF&\\3a&H50&\\shad0", row)
            event(3, at + font_tag + f"\\fs{size}\\bord{round(size*.13)}\\blur{round(size*.055)}\\3c{_ass_color(color)}&\\1a&HFF&\\3a&H20&\\shad0", row)
            event(4, at + font_tag + f"\\fs{size}\\bord{round(size*.035)}\\3c&H101010&\\blur1\\shad0\\1c&HFFFFFF&", row)
    return "\n".join(out)


def title_dialogue(text: str, start: float = 0.0, seconds: float | None = None, layout: str = "split") -> str:
    """The title shown from `start` for `seconds` (TITLE_SECONDS, default 3),
    centred on the gameplay half of the frame (TITLE_POS_Y): each line in a
    rounded pill or a framed headline card, popping in and fading out."""
    seconds = float(env("TITLE_SECONDS", "3")) if seconds is None else seconds
    design = env("TITLE_DESIGN", "headline")
    if design in {"meme", "marker", "duotone", "news", "comic", "glow"}:
        return _new_title_dialogue(text, start, seconds, layout, design)
    f = frame(layout)
    y, W = f["title_y"], f["w"]  # noqa: N806  (the frame's width, shadowing the vertical default)
    _, size = _title_font()
    width = _measure()
    lines = _wrap(_esc(" ".join(text.split())), width, f["title_max_w"])
    pad_x, pad_y, gap = round(size * .5), round(size * .26), round(size * .14)
    h = round(size * 1.08) + 2 * pad_y
    r = round(h * .3)
    pill, _, alpha = _background()
    design = env("TITLE_DESIGN", "headline")
    if design == "plain":
        pill = None
    if not pill:  # no background: lines sit a little closer together
        h = round(size * 1.12)
        gap = 0
    t0, t1 = _ts(start), _ts(start + seconds)
    pop = "\\fscx86\\fscy86\\t(0,220,0.6,\\fscx100\\fscy100)\\fad(180,350)"
    top = y - (len(lines) * h + (len(lines) - 1) * gap) / 2
    out = []
    if design == "headline":
        card_pad_x, card_pad_y = round(size * .34), round(size * .24)
        card_w = round(max(width(line) for line in lines) + card_pad_x * 2)
        card_h = round(len(lines) * h + max(0, len(lines) - 1) * gap + card_pad_y * 2)
        x, card_top = (W - card_w) // 2, round(top - card_pad_y)
        radius = round(min(card_h * .18, size * .6))
        shape = _pill(card_w, card_h, radius)
        at = f"\\an7\\pos({x},{card_top})"
        fill, text_color, alpha = _background()
        fill = fill or "#16131D"
        # A soft shadow and two offset color layers create the compact neon frame
        # in the reference, while the title stays legible over moving gameplay.
        out.append(f"Dialogue: 2,{t0},{t1},Title,,0,0,0,,{{{at}{pop}\\bord0\\shad0"
                   f"\\1c&H000000&\\1a&H60&\\blur14\\p1}}{_pill(card_w + 12, card_h + 14, radius + 6)}")
        out.append(f"Dialogue: 3,{t0},{t1},Title,,0,0,0,,{{\\an7\\pos({x},{card_top + 6}){pop}"
                   f"\\bord0\\shad0\\1c&HDA48FF&\\p1}}{shape}")
        out.append(f"Dialogue: 4,{t0},{t1},Title,,0,0,0,,{{{at}{pop}\\bord0\\shad0"
                   f"\\1c&HFFB849&\\p1}}{shape}")
        inner = _pill(card_w - 8, card_h - 8, max(2, radius - 4))
        out.append(f"Dialogue: 5,{t0},{t1},Title,,0,0,0,,{{\\an7\\pos({x + 4},{card_top + 4}){pop}"
                   f"\\bord0\\shad0\\1c{_ass_color(fill)}&\\1a&H{alpha:02X}&\\p1}}{inner}")
        for i, line in enumerate(lines):
            cy = round(top + i * (h + gap) + h / 2)
            at_text = f"\\an5\\pos({W // 2},{cy})\\org({W // 2},{y})"
            out.append(f"Dialogue: 6,{t0},{t1},Title,,0,0,0,,{{{at_text}{pop}"
                       f"\\bord2\\3c&H17111F&\\shad2\\1c{_ass_color(text_color)}&}}{line}")
        return "\n".join(out)
    for i, line in enumerate(lines):
        cy = round(top + i * (h + gap) + h / 2)
        w = width(line) + 2 * pad_x
        shape = _pill(w, h, r)
        # every piece is centred on the same point, so the pop scales them together
        at = f"\\an5\\pos({W // 2},{cy})\\org({W // 2},{y})"
        if pill:
            out.append(f"Dialogue: 2,{t0},{t1},Title,,0,0,0,,{{{at}{pop}\\bord0\\shad0\\1c&H000000&"
                       f"\\1a&H8C&\\blur14\\p1}}{_pill(w + 8, h + 8, r + 4)}")
            out.append(f"Dialogue: 3,{t0},{t1},Title,,0,0,0,,{{{at}{pop}\\bord0\\shad0"
                       f"\\1c{_ass_color(pill)}&\\1a&H{alpha:02X}&\\p1}}{shape}")
        out.append(f"Dialogue: 4,{t0},{t1},Title,,0,0,0,,{{{at}{pop}}}{line}")
    return "\n".join(out)


def build_ass(words: list[Word], path: Path, speakers: str = "all", title: str = "",
              layout: str = "split", colors: dict[str, str] | None = None) -> Path:
    """speakers: all = everyone in the main style | streamer = only the streamer |
    split = streamer in the main style, other voices as subtitles at the top |
    voices = everyone, each voice in its own color (voice_colors()); the word being
    said grows a little instead of turning yellow, so any color works.
    title: shown over the first few seconds (a Pick times title)."""
    others = [w for w in words if not w.streamer] if speakers == "split" else []
    if speakers in ("streamer", "split"):
        words = [w for w in words if w.streamer]
    per_chunk = int(env("CAPTION_WORDS", "3"))
    upper = env("CAPTION_UPPERCASE", "1") == "1"
    font = env("CAPTION_FONT", "Arial Black")
    if any(is_cjk(w.text) for w in words):  # Arial Black has no Japanese/Chinese: a bold font that does
        font = env("CAPTION_CJK_FONT", "Yu Gothic UI Bold")
    f = frame(layout)
    size = f["size"]
    base = _ass_color(env("CAPTION_COLOR", "#FFFFFF"))
    hi = _ass_color(env("CAPTION_HIGHLIGHT", "#FFD700"))
    # Vertical position: distance from the bottom edge. ~30% up keeps it clear of
    # the TikTok/Reels caption & button overlays.
    margin_v = f["margin_v"]
    # other voices (split mode): smaller italic lines in a dark box, top of the frame
    game_font = env("CAPTION_GAME_FONT", "Arial")
    game_size = int(env("CAPTION_GAME_SIZE", "50"))
    game_margin = f["game_margin"]  # pixels down from the top

    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {f["w"]}
PlayResY: {f["h"]}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,{font},{size},{base},{base},&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,6,2,2,60,60,{margin_v},1
Style: Game,{game_font},{game_size},&H00FFFFFF,&H00FFFFFF,&H00000000,&H99000000,0,-1,0,0,100,100,0,0,3,10,0,8,80,80,{game_margin},1
{title_style()}

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = []
    colored = speakers == "voices"
    palette, order = voice_colors(), voice_order(words) if colored else []
    if colored:  # a group of words never mixes two voices
        chunks, run = [], []
        for w in words:
            if run and w.voice != run[-1].voice:
                chunks += _chunks(run, per_chunk, f["max_chars"])
                run = []
            run.append(w)
        chunks += _chunks(run, per_chunk, f["max_chars"])
    else:
        chunks = _chunks(words, per_chunk, f["max_chars"])
    for ci, chunk in enumerate(chunks):
        texts = [_esc(w.text.upper() if upper else w.text) for w in chunk]
        if colored:
            who = chunk[0].voice
            if colors is not None:  # named voices (voices.py): each voice's color is given
                color = _ass_color(colors.get(who) or "#FFFFFF")
            else:
                color = _ass_color(palette[order.index(who) % len(palette)] if who in order else "#FFFFFF")
        next_start = chunks[ci + 1][0].start if ci + 1 < len(chunks) else None
        for wi, w in enumerate(chunk):
            start = w.start
            # Hold each frame until the next word starts (no flicker in small gaps).
            if wi + 1 < len(chunk) and chunk[wi + 1].start - w.end < 0.6:
                end = chunk[wi + 1].start
            elif wi + 1 < len(chunk):
                end = w.end + 0.15
            elif next_start is not None and next_start - w.end < 0.6:
                end = next_start
            else:
                end = w.end + 0.15
            if end <= start:
                end = start + 0.05
            if colored:
                parts = [f"{{\\fscx114\\fscy114}}{t}{{\\fscx100\\fscy100}}" if j == wi else t
                         for j, t in enumerate(texts)]
                lines.append(f"Dialogue: 0,{_ts(start)},{_ts(end)},Cap,,0,0,0,,{{\\c{color}}}{join_words(parts, texts)}")
                continue
            parts = [
                f"{{\\c{hi}}}{t}{{\\c{base}}}" if j == wi else t
                for j, t in enumerate(texts)
            ]
            lines.append(f"Dialogue: 0,{_ts(start)},{_ts(end)},Cap,,0,0,0,,{join_words(parts, texts)}")

    for line in _game_lines(others, int(env("CAPTION_GAME_MAX_CHARS", "40"))):
        text = _esc(join_words([w.text for w in line]))
        lines.append(f"Dialogue: 1,{_ts(line[0].start)},{_ts(line[-1].end + 0.3)},Game,,0,0,0,,{text}")

    if title.strip():
        lines.append(title_dialogue(title, layout=layout))
    path.write_text(header + "\n".join(lines) + "\n", encoding="utf-8")
    return path


def build_voice_rows(words: list[Word], path: Path, colors: dict[str, str], title: str = "",
                     layout: str = "split", max_rows: int = 4) -> list[dict]:
    """Named voices (voices.py): each voice on its own caption row, left-aligned
    after room for the person's picture, so people talking over each other don't
    cut each other's lines off. The person who talks most gets the bottom row.
    Writes the .ass and returns where the pictures go:
    [{"voice", "x", "y", "size", "shown": [[start, end], ...]}]."""
    f = frame(layout)
    talk: dict[str, float] = {}
    for w in words:
        talk[w.voice or ""] = talk.get(w.voice or "", 0.0) + max(0.0, w.end - w.start)
    order = sorted(talk, key=lambda k: -talk[k])
    n_rows = max(1, min(max_rows, len(order)))
    size = f["size"] if n_rows == 1 else round(f["size"] * .78)
    pic = round(size * 1.3)
    row_h = pic + round(size * .3)
    side = 40 if f["w"] < 1500 else 70
    x_pic = side
    x_text = x_pic + pic + round(size * .28)
    max_chars = max(8, int((f["w"] - x_text - side) / (size * .62)))
    bottom = f["h"] - f["margin_v"]
    per_chunk = int(env("CAPTION_WORDS", "3"))
    upper = env("CAPTION_UPPERCASE", "1") == "1"
    font = env("CAPTION_FONT", "Arial Black")
    if any(is_cjk(w.text) for w in words):
        font = env("CAPTION_CJK_FONT", "Yu Gothic UI Bold")
    hold = float(env("CAPTION_ROW_HOLD", "0.8"))  # a row stays up this long after its last word

    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {f["w"]}
PlayResY: {f["h"]}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,{font},{size},&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,6,2,1,0,0,0,1
{title_style()}

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines, rows = [], []
    for r, voice in enumerate(order):
        row = r % n_rows
        y = bottom - row * row_h
        color = _ass_color(colors.get(voice) or "#FFFFFF")
        mine = [w for w in words if (w.voice or "") == voice]
        chunks = _chunks(mine, per_chunk, max_chars)
        shown = []
        for ci, chunk in enumerate(chunks):
            texts = [_esc(w.text.upper() if upper else w.text) for w in chunk]
            next_start = chunks[ci + 1][0].start if ci + 1 < len(chunks) else None
            for wi, w in enumerate(chunk):
                if wi + 1 < len(chunk):
                    end = chunk[wi + 1].start if chunk[wi + 1].start - w.end < 0.6 else w.end + 0.15
                else:  # the line stays up a moment, until this voice's next line at most
                    end = w.end + hold if next_start is None else min(next_start, w.end + hold)
                end = max(end, w.start + 0.05)
                parts = [f"{{\\fscx114\\fscy114}}{t}{{\\fscx100\\fscy100}}" if j == wi else t
                         for j, t in enumerate(texts)]
                lines.append(f"Dialogue: 0,{_ts(w.start)},{_ts(end)},Cap,,0,0,0,,"
                             f"{{\\an1\\pos({x_text},{y})\\c{color}}}{join_words(parts, texts)}")
            a, b = round(chunk[0].start, 2), round(end, 2)
            if shown and a - shown[-1][1] < 0.05:
                shown[-1][1] = b
            else:
                shown.append([a, b])
        # the picture is centred on the text's line
        rows.append({"voice": voice, "x": x_pic, "y": round(y - size * .62 - pic / 2), "size": pic,
                     "shown": shown})
    if title.strip():
        lines.append(title_dialogue(title, layout=layout))
    path.write_text(header + "\n".join(lines) + "\n", encoding="utf-8")
    return rows


_FFMPEG_CANDIDATES = [
    "/opt/homebrew/opt/ffmpeg-full/bin/ffmpeg",  # Apple Silicon Homebrew
    "/usr/local/opt/ffmpeg-full/bin/ffmpeg",     # Intel Homebrew
    "ffmpeg",
]
_ffmpeg_cache: str | None = None


def _has_subtitles_filter(binary: str) -> bool:
    try:
        r = subprocess.run([binary, "-hide_banner", "-filters"],
                           capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return any(line.split()[1:2] == ["subtitles"] for line in r.stdout.splitlines())


def find_ffmpeg() -> str:
    """An ffmpeg that can burn subtitles. Homebrew's plain `ffmpeg` is built
    without libass, so prefer `ffmpeg-full` (brew install ffmpeg-full)."""
    global _ffmpeg_cache
    if _ffmpeg_cache:
        return _ffmpeg_cache
    candidates = [env("FFMPEG_BIN")] if env("FFMPEG_BIN") else _FFMPEG_CANDIDATES
    for c in candidates:
        if _has_subtitles_filter(c):
            _ffmpeg_cache = c
            return c
    raise SystemExit(
        "No ffmpeg with subtitle support (libass) found, so captions can't be burned in.\n"
        "  Fix: brew install ffmpeg-full   (or set FFMPEG_BIN=/path/to/ffmpeg)\n"
        "  Or set CAPTIONS=0 in .env to skip captions.")


_encoder_cache: list[str] | None = None


def encoder_args() -> list[str]:
    """Video encoder for the final render.

    VIDEO_ENCODER=auto (default) uses the NVIDIA GPU encoder (NVENC) when an
    NVIDIA driver is present and ffmpeg supports it, else libx264 on the CPU.
    """
    global _encoder_cache
    if _encoder_cache is not None:
        return _encoder_cache
    choice = env("VIDEO_ENCODER", "auto")
    if choice == "auto":
        choice = "libx264"
        if shutil.which("nvidia-smi"):
            r = subprocess.run([find_ffmpeg(), "-hide_banner", "-encoders"],
                               capture_output=True, text=True)
            if "h264_nvenc" in r.stdout:
                choice = "h264_nvenc"
    if choice == "h264_nvenc":
        _encoder_cache = ["-c:v", "h264_nvenc", "-preset", "p5", "-tune", "hq",
                          "-rc", "vbr", "-cq", "21", "-b:v", "0"]
    else:
        _encoder_cache = ["-c:v", choice, "-preset", "medium", "-crf", "20"]
    print(f"[render] video encoder: {choice}", flush=True)
    return _encoder_cache


def _box(spec: str) -> tuple[str, str, str, str]:
    """'x,y,w,h' in 1920x1080 pixels -> ffmpeg crop expressions that scale to
    the real input size (so the same setting works for 720p or 4K sources)."""
    x, y, w, h = (float(v) for v in spec.split(","))
    return (f"iw*{w}/1920", f"ih*{h}/1080", f"iw*{x}/1920", f"ih*{y}/1080")


DEFAULT_FACECAM_BOX = "1500,740,420,280"


def _on_blur(w: int, h: int) -> str:
    """The whole frame, as wide as the output, over a blurred, darker copy of itself."""
    return ("[0:v]split=2[b][f];"
            f"[b]scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},"
            "boxblur=28:2,eq=brightness=-0.07:saturation=1.2[bg];"
            f"[f]scale={w}:-2[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1[v]")


def layout_filter(layout: str, facecam_box: str | None = None) -> str:
    """ffmpeg filter graph from input [0:v] to a stream labelled [v] in the
    layout's frame (LAYOUTS).

    layouts:
      track     - input is already 9:16 (ClipsAI face tracking); just scale/pad
      center    - centre crop of a 16:9 source
      split     - gameplay on top, facecam (facecam_box, else FACECAM_BOX) on the bottom
      split-top - the same with the facecam on top
      blur      - the whole 16:9 frame in the middle of a vertical frame, blurred copy behind
      square    - the same in a 1:1 frame
      landscape - the original 16:9 frame (1920x1080)
    """
    if layout == "blur":
        return _on_blur(W, H)
    if layout == "square":
        return _on_blur(1080, 1080)
    if layout == "landscape":
        return ("[0:v]scale=1920:1080:force_original_aspect_ratio=decrease,"
                "pad=1920:1080:(ow-iw)/2:(oh-ih)/2,setsar=1[v]")
    if layout in ("split", "split-top"):
        top = int(env("SPLIT_TOP_HEIGHT", "1200"))
        bottom = H - top
        box = facecam_box or env("FACECAM_BOX", DEFAULT_FACECAM_BOX)
        cw, ch, cx, cy = _box(DEFAULT_FACECAM_BOX if box == "auto" else box)
        return (
            "[0:v]split=2[g][c];"
            # gameplay: centre crop to the top panel's shape, full source height
            f"[g]crop=w='min(iw,ih*{W}/{top})':h=ih,scale={W}:{top},setsar=1[gt];"
            # facecam: crop the box, then fill the bottom panel
            f"[c]crop=w={cw}:h={ch}:x={cx}:y={cy},"
            f"scale={W}:{bottom}:force_original_aspect_ratio=increase,"
            f"crop={W}:{bottom},setsar=1[cb];"
            + ("[cb][gt]vstack=inputs=2[v]" if layout == "split-top" else "[gt][cb]vstack=inputs=2[v]")
        )
    if layout == "center":
        return f"[0:v]crop=w='min(iw,ih*9/16)':h=ih,scale={W}:{H},setsar=1[v]"
    return (f"[0:v]scale={W}:{H}:force_original_aspect_ratio=decrease,"
            f"pad={W}:{H}:(ow-iw)/2:(oh-ih)/2,setsar=1[v]")


def render(video_in: Path, video_out: Path, layout: str, ass_file: Path | None = None,
           facecam_box: str | None = None) -> Path:
    """Lay out to the layout's frame and (optionally) burn subtitles, in one ffmpeg pass."""
    graph = layout_filter(layout, facecam_box)
    if ass_file is not None:
        # Run inside the .ass folder and pass a bare filename: the subtitles filter
        # chokes on spaces/colons in paths (e.g. "Application Support").
        graph = graph.removesuffix("[v]") + f"[pre];[pre]subtitles={ass_file.name}[v]"
    cwd = ass_file.parent if ass_file is not None else video_out.parent
    cmd = [find_ffmpeg(), "-y", "-loglevel", "error", "-i", str(video_in.resolve()),
           "-filter_complex", graph, "-map", "[v]", "-map", "0:a?",
           *encoder_args(),
           "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k",
           "-movflags", "+faststart", str(video_out.resolve())]
    subprocess.run(cmd, check=True, cwd=cwd)
    return video_out


def burn(video_in: Path, ass_file: Path, video_out: Path, layout: str = "track",
         facecam_box: str | None = None) -> Path:
    return render(video_in, video_out, layout, ass_file, facecam_box)


def add_captions(video_in: Path, transcription_words, clip_start: float, clip_end: float,
                 video_out: Path, layout: str = "track", is_streamer=None,
                 speakers: str = "all", facecam_box: str | None = None, title: str = "",
                 voice_of=None, speech_turns: list | None = None) -> Path:
    # CAPTION_OFFSET (seconds, can be negative) nudges all captions if they
    # look early/late, e.g. when the trim landed slightly off the timestamp.
    shift = float(env("CAPTION_OFFSET", "0"))
    words = words_in_range(transcription_words, clip_start - shift, clip_end - shift, is_streamer, voice_of)
    words = lead_words(words, float(env("CAPTION_LEAD", "0.15")))
    if speech_turns:
        relative = [(max(0.0, t[0] - clip_start), t[1] - clip_start)
                    for t in speech_turns if t[1] > clip_start and t[0] < clip_end]
        words = snap_to_speech(words, relative)
    from .translate import translate_words
    words = translate_words(words)  # CAPTION_LANG: the captions in the language you chose
    mode = "voices" if voice_of else (speakers if is_streamer else "all")
    ass = build_ass(words, video_out.with_suffix(".ass"), mode, title, layout)
    return burn(video_in, ass, video_out, layout, facecam_box)
