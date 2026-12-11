"""Tell the streamer's voice apart from game/video voices, for captions.

Streams have one mixed audio track, so who said what is worked out per sentence
of the transcript from two signals:

1. Language of the sentence's text. With TRANSCRIBE_PROMPT, Whisper writes each
   line in the language it was spoken, so a sentence in the streamer's language
   (TRANSCRIBE_LANG) is the streamer and one in the game's (GAME_LANG, default
   en) is the game unless the voice says otherwise. (Word lists for
   Indonesian/English: _STOPWORDS.)
2. Voice. Speaker diarization (pyannote, PYANNOTE_MODEL) splits the audio into
   turns, and each turn is compared with a saved voice-print of the streamer,
   per channel: <Clipping folder>/voices/<Channel>.json. A game-language
   sentence scoring VOICE_MATCH_OTHER_LANG or more is his ("Hell nah!", "I need
   my money, bro"); the voice also decides when the text says nothing (same
   language, or too few words).

The voice-print is made the first time a channel is seen: the voice that recurs
in the most sections of the run (with --peaks 3 the streamer is in all three,
game characters rarely are); with a single section, whoever talks most. Delete
the file to make it again. Each section's diarization is cached in
work/<id>/speakers.json.
"""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import numpy as np

from .common import env, read_manifest

_pipeline = None

# Common words, to tell an Indonesian sentence from an English one.
_STOPWORDS = {
    "id": set("""gue gua lo lu ya yang aku kamu sih nih dan di ke gak ga nggak enggak udah sudah
        coba emang lagi ada apa kita tuh dong kan juga sama buat mau aja saja banget kok deh dari
        untuk tapi kalau kalo bisa tadi terus jadi mana siapa kenapa gimana gitu anjay loh lah cuy
        bang kak kakak gila dia mereka tidak belum akan punya lihat liat buka ini itu kayak
        biar wkwk""".split()),
    "en": set("""the a an and to of you i me my is are was were it that this what why who have has
        do don't not no yes i'm you're it's he she we they your for with on in at be just know
        want can get gonna wanna about like so but or if there here up out all think need come
        see tell go did does been would could should their them him her his our""".split()),
}


def _pipe():
    global _pipeline
    if _pipeline is None:
        import torch
        from pyannote.audio import Pipeline

        model = env("PYANNOTE_MODEL", "pyannote/speaker-diarization-community-1")
        _pipeline = Pipeline.from_pretrained(model, token=env("PYANNOTE_AUTH_TOKEN", required=True))
        if _pipeline is None:
            raise SystemExit(f"Could not load {model}. Accept its terms on https://huggingface.co/{model} "
                             "while logged in, and check PYANNOTE_AUTH_TOKEN in .env.")
        device = env("CLIPSAI_DEVICE") or ("cuda" if torch.cuda.is_available() else "cpu")
        _pipeline.to(torch.device(device))
    return _pipeline


def diarize(video_dir: Path) -> dict:
    """{"turns": [[start, end, label, embedding | None], ...],
        "embeddings": {label: [...]}, "talk": {label: seconds}}"""
    cache = video_dir / "speakers.json"
    # SPEAKERS_NUM: how many people talk (the app's "People talking"), else pyannote guesses
    num = int(env("SPEAKERS_NUM") or 0) or None
    if cache.exists():
        data = json.loads(cache.read_text(encoding="utf-8"))
        if data.get("num") == num:
            return data
    manifest = read_manifest(video_dir)
    src = Path(manifest.get("source_file") or video_dir / "source.mp4")
    print(f"[speakers] finding voices in {video_dir.name}…", flush=True)
    data = diarize_file(src, video_dir / "speakers.wav", num)
    cache.write_text(json.dumps(data), encoding="utf-8")
    return data


def diarize_file(src: Path, wav: Path, num: int | None = None) -> dict:
    """Speaker detection on any audio/video file (see diarize); wav is a scratch file."""
    from .captions import find_ffmpeg
    from .compat import _load_wav

    subprocess.run([find_ffmpeg(), "-v", "error", "-y", "-i", str(src), "-ac", "1", "-ar", "16000",
                    str(wav)], check=True)
    waveform, sr = _load_wav(str(wav))
    out = _pipe()({"waveform": waveform, "sample_rate": sr}, **({"num_speakers": num} if num else {}))
    wav.unlink(missing_ok=True)
    ann = out.speaker_diarization
    # exclusive = one speaker at a time, which is what word captions need
    excl = getattr(out, "exclusive_speaker_diarization", None) or ann
    labels = ann.labels()
    talk: dict[str, float] = {}
    for turn, _, spk in ann.itertracks(yield_label=True):
        talk[spk] = talk.get(spk, 0.0) + turn.duration

    # Clusters can merge similar voices (the streamer and a male game character),
    # so each turn also gets its own voice embedding.
    turns: list[list] = []
    for t, _, spk in excl.itertracks(yield_label=True):
        if turns and turns[-1][2] == spk and t.start - turns[-1][1] < 0.3:
            turns[-1][1] = t.end
        else:
            turns.append([t.start, t.end, spk])
    for turn in turns:
        s, e = turn[0], turn[1]
        emb = None
        if e - s >= 0.5:
            x = np.asarray(_pipe()._embedding(waveform[:, int(s * sr):int(e * sr)].unsqueeze(0))[0],
                           dtype=float)
            emb = x.round(5).tolist() if np.all(np.isfinite(x)) else None
        turn[:] = [round(s, 3), round(e, 3), turn[2], emb]

    return {
        "turns": turns,
        "embeddings": {spk: np.asarray(out.speaker_embeddings[i], dtype=float).round(5).tolist()
                       for i, spk in enumerate(labels)},
        "talk": {spk: round(s, 1) for spk, s in talk.items()},
        "num": num,
    }


def _unit(v) -> np.ndarray:
    v = np.asarray(v, dtype=float)
    n = np.linalg.norm(v)
    return v / n if n and np.isfinite(n) else np.zeros_like(v)


def _voice_file(video_dir: Path) -> Path:
    from .export import _video_meta, library_root, safe_name

    channel = _video_meta(read_manifest(video_dir), video_dir)[0]
    return library_root() / "voices" / f"{safe_name(channel, 60)}.json"


def _threshold() -> float:
    return float(env("VOICE_MATCH", "0.55"))


def prepare(video_dirs: list[Path]) -> None:
    """Diarize the sections and make the streamer's voice-print for any channel
    that doesn't have one yet."""
    by_file: dict[Path, list[Path]] = {}
    for d in video_dirs:
        diarize(d)
        by_file.setdefault(_voice_file(d), []).append(d)
    for vf, dirs in by_file.items():
        if not vf.exists():
            _enroll(vf, dirs)


def _enroll(vf: Path, dirs: list[Path]) -> None:
    th = _threshold()
    cands = []  # (dir index, label, unit embedding, talk seconds)
    for i, d in enumerate(dirs):
        data = diarize(d)
        for spk, emb in data["embeddings"].items():
            if data["talk"].get(spk, 0) >= 5:
                cands.append((i, spk, _unit(emb), data["talk"][spk]))
    if not cands:
        print("[speakers] no clear voices to learn the streamer from; captions show everyone")
        return
    best, best_score, best_matches = None, (-1, 0.0), []
    for c in cands:
        matches = {}
        for o in cands:
            if o[0] != c[0] and float(c[2] @ o[2]) >= th:
                if o[0] not in matches or o[3] > matches[o[0]][3]:
                    matches[o[0]] = o
        score = (len(matches), c[3])
        if score > best_score:
            best, best_score, best_matches = c, score, list(matches.values())
    method = ("recurs in {} of {} sections".format(best_score[0] + 1, len(dirs)) if best_score[0]
              else "talks most (only one section to learn from; check the captions)")
    voice = _unit(np.mean([best[2], *[m[2] for m in best_matches]], axis=0))
    vf.parent.mkdir(parents=True, exist_ok=True)
    vf.write_text(json.dumps({"embedding": voice.round(5).tolist(), "method": method,
                              "enrolled_from": [dirs[best[0]].name, *[dirs[m[0]].name for m in best_matches]]},
                             indent=1), encoding="utf-8")
    print(f"[speakers] saved the streamer's voice for this channel ({method}): {vf}")


def text_language(text: str, langs: tuple[str, str]) -> str | None:
    """Which of two languages a sentence is in, by common words; None if unclear
    (or a language without a word list)."""
    if not all(lang in _STOPWORDS for lang in langs):
        return None
    words = re.findall(r"[\w']+", text.lower())
    score = {lang: sum(w in _STOPWORDS[lang] for w in words) for lang in langs}
    a, b = langs
    if score[a] == score[b]:
        return None
    return a if score[a] > score[b] else b


def streamer_test(video_dir: Path, transcription):
    """A function (start, end) -> True if the streamer is speaking then (section
    time), or None if there's no voice-print to compare with."""
    vf = _voice_file(video_dir)
    if not vf.exists():
        return None
    voice = _unit(json.loads(vf.read_text(encoding="utf-8"))["embedding"])
    data = diarize(video_dir)
    th = _threshold()
    ours = {spk for spk, emb in data["embeddings"].items() if float(_unit(emb) @ voice) >= th}

    def voice_says(start: float, end: float) -> bool | None:
        """Voice match over start..end, weighted by overlap; None if no turn there."""
        yes = no = 0.0
        for s, e, spk, emb in data["turns"]:
            o = min(end, e) - max(start, s)
            if o <= 0:
                continue
            match = float(_unit(emb) @ voice) >= th if emb else spk in ours
            yes, no = (yes + o, no) if match else (yes, no + o)
        return None if yes == no == 0 else yes > no

    # His lines in the game's language (shouted "Hell nah!") score lower than his
    # normal voice (0.3-0.55 vs 0.6+); game voices score around 0.0-0.15.
    other_th = float(env("VOICE_MATCH_OTHER_LANG", "0.35"))
    main = env("TRANSCRIBE_LANG") or ""
    game = env("GAME_LANG") or "en"
    langs = (main, game) if main and main != game else None

    sentences = []  # (start, end, is_streamer)
    # get_sentence_info: ClipsAI's .sentences property builds its objects wrongly
    for s in transcription.get_sentence_info():
        if s.get("start_time") is None or s.get("end_time") is None:
            continue
        start, end = float(s["start_time"]), float(s["end_time"])
        lang = text_language(s["sentence"], langs) if langs else None
        voiced = voice_says(start, end)
        if lang == main:
            verdict = True
        elif lang is not None:  # the game's language: game, unless it's his voice
            score = _voice_score(data, voice, start, end)
            verdict = voiced is True if score is None else score >= other_th
        else:
            verdict = True if voiced is None else voiced
        sentences.append((start, end, verdict))
    if sentences and not any(v for _, _, v in sentences):
        print(f"[speakers] {video_dir.name}: the streamer wasn't found in this section")

    def is_streamer(start: float, end: float) -> bool:
        mid = (start + end) / 2
        for s, e, v in sentences:
            if s <= mid <= e:
                return v
        near = min(sentences, key=lambda t: min(abs(mid - t[0]), abs(mid - t[1])), default=None)
        return near[2] if near else True

    return is_streamer


def _voice_score(data: dict, voice, start: float, end: float) -> float | None:
    """Voice-print similarity over start..end, averaged over the turns that have
    their own embedding (weighted by overlap); None if there are none. Turns are
    used rather than cluster labels, which can merge the streamer with a game
    character."""
    total = weight = 0.0
    for s, e, _, emb in data["turns"]:
        o = min(end, e) - max(start, s)
        if o > 0 and emb:
            total += o * float(_unit(emb) @ voice)
            weight += o
    return total / weight if weight else None


def turn_voices(video_dir: Path, people: list[dict] | None = None) -> list[tuple]:
    """The section's speaker turns as (start, end, voice key, embedding). A turn
    whose own voice-print clearly matches one of `people` (the video's streamers,
    from voices.py) is "p:<person id>", wherever the detection clustered it (it
    sometimes lumps two people together); the rest keep their detection label,
    "v:<label>". Clearly = VOICE_TURN_MATCH (0.45) or more and VOICE_TURN_MARGIN (0.1)
    ahead of the next person, or 0.1 less but 0.05 further ahead.
    (Learned from solo streams, two streamers' voice-prints are about 0.4 alike;
    a turn of theirs scores 0.5-0.9 with their own.)"""
    from .voices import profile
    data = diarize(video_dir)
    profiles = [(p["id"], profile(p)) for p in people or [] if p.get("samples")]
    th, margin = float(env("VOICE_TURN_MATCH", "0.45")), float(env("VOICE_TURN_MARGIN", "0.1"))
    out = []
    for s, e, spk, emb in data["turns"]:
        key = f"v:{spk}"
        if emb and profiles:
            v = _unit(emb)
            scores = sorted(((float(v @ c), pid) for pid, c in profiles), reverse=True)
            best, pid = scores[0]
            runner = scores[1][0] if len(scores) > 1 else -1.0
            # a quieter or shorter turn counts when it's far closer to one person than any other
            if (best >= th and best - runner >= margin) or (best >= th - .1 and best - runner >= margin + .05):
                key = f"p:{pid}"
        out.append((s, e, key, emb))
    # a short turn (no voice-print of its own) between two turns of the same person is theirs
    for i, (s, e, key, emb) in enumerate(out):
        if emb is None and 0 < i < len(out) - 1:
            before, after = out[i - 1][2], out[i + 1][2]
            if before == after and before.startswith("p:") and out[i + 1][0] - out[i - 1][1] < 2.0:
                out[i] = (s, e, before, emb)
    return out


def voice_test(video_dir: Path, people: list[dict] | None = None):
    """A function (start, end) -> the voice speaking most then (section time), as
    "p:<person id>" or "v:<detection label>" (see turn_voices), for the named-voice
    captions; voices.py works out who each "v:" voice is. Between turns the nearest
    turn (within 2 s) counts, so a word never loses its voice to a tiny gap."""
    turns = [(s, e, key) for s, e, key, _ in turn_voices(video_dir, people)]

    def voice_of(start: float, end: float) -> str | None:
        talk: dict[str, float] = {}
        for s, e, label in turns:
            o = min(end, e) - max(start, s)
            if o > 0:
                talk[label] = talk.get(label, 0.0) + o
        if talk:
            return max(talk, key=talk.get)
        mid = (start + end) / 2
        near = min(turns, key=lambda t: min(abs(mid - t[0]), abs(mid - t[1])), default=None)
        if near and min(abs(mid - near[0]), abs(mid - near[1])) <= 2.0:
            return near[2]
        return None

    return voice_of


def voice_prints(video_dir: Path, start: float, end: float, people: list[dict] | None = None) -> dict[str, list]:
    """Each voice's voice-print within start..end (section time): the average of
    its turns' embeddings there, else its whole-section embedding."""
    data = diarize(video_dir)
    sums: dict[str, list] = {}
    for s, e, key, emb in turn_voices(video_dir, people):
        o = min(end, e) - max(start, s)
        if o > 0 and emb:
            sums.setdefault(key, []).append(_unit(emb) * o)
    out = {k: _unit(np.sum(v, axis=0)).round(5).tolist() for k, v in sums.items()}
    for spk, emb in data["embeddings"].items():
        out.setdefault(f"v:{spk}", _unit(emb).round(5).tolist())
    return out
