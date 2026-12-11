"""Stage 2 — ClipsAI: find the best segments, trim them, lay out to 9:16, caption.

Usage:
    python -m pipeline.clip work/<video_id> [--top 5]

Produces work/<id>/clips/clip_XX_final.mp4 (1080x1920 or the layout's frame, burned-in word-by-word
captions unless CAPTIONS=0) and records each clip (start/end, transcript text,
suggested caption) in work/<id>/manifest.json.

Layouts (LAYOUT in .env, or the app's Format; see captions.LAYOUTS):
  split     - gameplay on top, facecam (FACECAM_BOX) below. For streams/gaming.
  split-top - facecam on top, gameplay below.
  blur      - the whole frame in a vertical frame over a blurred copy of itself.
  center    - plain centre crop.
  landscape - the original 16:9 frame, 1920x1080.
  square    - the whole frame in a 1:1 frame over a blurred copy.
  track     - ClipsAI face/speaker tracking (needs PYANNOTE_AUTH_TOKEN). For podcasts.

Clip choice: ClipFinder splits the transcript into topic segments. If the
manifest has a `peak_center` (set when fetching "Most replayed" sections), the
segment closest to that moment wins; otherwise segments are kept in timeline
order. If no segment fits CLIP_MIN/MAX_SECONDS, a window snapped to sentence
boundaries around the peak is used instead.
"""
from __future__ import annotations

import argparse
import dataclasses
import hashlib
import re
from pathlib import Path

from clipsai import AudioVideoFile, ClipFinder, MediaEditor, Transcriber, resize
from clipsai.filesys.json_file import JSONFile
from clipsai.transcribe.transcription import Transcription

from . import bilingual, compat, facecam, speakers
from .captions import (DEFAULT_FACECAM_BOX, add_captions, build_ass, caption_words, clean_text, find_ffmpeg,
                       is_cjk, join_words, render)
from .common import env, load_env, read_manifest, write_manifest

compat.apply()  # make ClipsAI work with pyannote 4 etc. (see compat.py)


def _caption_from_text(text: str, limit: int = 90) -> str:
    """First sentence of the clip, trimmed to `limit` chars (TikTok title max is 90)."""
    text = re.sub(r"\s+", " ", text).strip()
    first = re.split(r"(?<=[.!?])\s|(?<=[。！？])", text, maxsplit=1)[0]
    if is_cjk(first):  # Japanese/Chinese: up to the first sentence mark, and shorter (dense script)
        end = re.search(r"[!?。！？…]", first[6:])
        first = first[:6 + end.end()] if end else first
        limit = min(limit, 40)
    if len(first) > limit:
        first = first[: limit - 1].rsplit(" ", 1)[0] + "…"
    return first


def _words_text(transcription, start: float, end: float) -> str:
    # join_words: no spaces inside Japanese/Chinese
    return join_words([w.text.strip() for w in transcription.words
                       if w.start_time is not None and start <= w.start_time < end and w.text.strip()])


def _sentence_window(transcription, center: float, min_len: float, max_len: float):
    """Fallback clip: sentence-aligned window of ~min..max seconds around `center`."""
    sents = [s for s in transcription.sentences if s.start_time is not None]
    if not sents:
        return None
    target_start = center - (min_len + max_len) / 4
    first = min(sents, key=lambda s: abs(s.start_time - target_start))
    start = first.start_time
    end = start
    for s in sents:
        if s.start_time < start:
            continue
        if s.end_time - start > max_len:
            break
        end = s.end_time
    if end - start < min_len:  # sentences too long/short: hard window
        end = start + min_len
    return float(start), float(end)


def pick_clips(transcription, top: int, min_len: float, max_len: float,
               peak_center: float | None) -> list[dict]:
    candidates = ClipFinder().find_clips(transcription=transcription)
    full_text = transcription.text
    picked = []
    for c in candidates:
        start, end = float(c.start_time), float(c.end_time)
        if min_len <= end - start <= max_len:
            picked.append({"start": start, "end": end,
                           "text": full_text[int(c.start_char):int(c.end_char)].strip()})
    print(f"[clip] ClipFinder returned {len(candidates)} segments, "
          f"{len(picked)} fit {min_len:g}-{max_len:g}s")
    if peak_center is not None:
        picked.sort(key=lambda p: abs((p["start"] + p["end"]) / 2 - peak_center))
    picked = picked[:top]
    if not picked and peak_center is not None:
        win = _sentence_window(transcription, peak_center, min_len, max_len)
        if win:
            print("[clip] no ClipFinder segment fits; using sentence window around the peak")
            picked = [{"start": win[0], "end": win[1],
                       "text": _words_text(transcription, *win)}]
    return picked


def spoken_language() -> str | None:
    """The language spoken in this video: SPOKEN_LANG (set per job by the app: a code,
    or "auto" to let the model detect it), else your usual TRANSCRIBE_LANG."""
    spoken = (env("SPOKEN_LANG") or "").strip().lower()
    if spoken == "auto":
        return None
    return spoken or (env("TRANSCRIBE_LANG") or None)


def _speech_turns(video_dir: Path) -> list:
    """Diarization speech boundaries, for correcting late ASR utterance starts."""
    import json
    try:
        return json.loads((video_dir / "speakers.json").read_text(encoding="utf-8")).get("turns", [])
    except (OSError, ValueError):
        return []


def _transcribe(src: Path, cache: Path, lang: str | None, device: str | None):
    """Transcribe with WhisperX, or reuse the saved transcript.json (so clips can
    be re-cut or re-styled without transcribing again). The model and prompt
    settings that made it are saved next to it; changing them transcribes again."""
    # ClipsAI defaults to the "tiny" Whisper model without a CUDA GPU, which is too
    # inaccurate for captions. auto = large-v3 on an NVIDIA GPU, small on CPU.
    import torch

    from . import asr
    on_gpu = torch.cuda.is_available() and device != "cpu"
    if asr.engine() == "cohere":
        tag = f"cohere-transcribe-2.0 lang={lang or 'auto'}"
        saved = _saved_transcript(cache, tag)
        if saved:
            return saved
        print(f"[clip] transcribing {src.name} with Cohere Transcribe 2.0…")
        transcription = asr.cohere_transcribe(str(src), lang)
        _save_transcript(cache, tag, transcription)
        return transcription
    model_size = env("WHISPER_MODEL", "auto")
    if model_size == "auto":
        model_size = "large-v3" if on_gpu else "small"
    # Whisper writes everything in TRANSCRIBE_LANG, translating other speech (English
    # game cutscenes in an Indonesian stream). A prompt in the stream's mixed style
    # makes it keep each language as spoken.
    # The prompt and the game language are tuned for your usual streams (TRANSCRIBE_LANG):
    # a video in another language (SPOKEN_LANG) is transcribed plainly
    tuned = lang is not None and lang == (env("TRANSCRIBE_LANG") or None)
    prompt = (env("TRANSCRIBE_PROMPT") or None) if tuned else None
    # the game's language, when it differs from the streamer's (see bilingual.py)
    game = (env("GAME_LANG") or None) if tuned else None
    if game == lang or not lang:
        game = None
    tag = model_size + (f" prompt={hashlib.sha1(prompt.encode()).hexdigest()[:8]}" if prompt else "")
    tag += f" game={game} whisper-times+fill" if game else ""
    if not tuned:  # another language than your usual one: the language is part of the transcript
        tag += f" lang={lang or 'auto'} whisper-times+gaps"
    saved = _saved_transcript(cache, tag)
    if saved:
        return saved

    print(f"[clip] transcribing {src.name}…")
    print(f"[clip] Whisper model: {model_size} on {'GPU' if on_gpu else 'CPU'}")
    transcriber = Transcriber(
        model_size=model_size,
        device="cuda" if on_gpu else "cpu",
        precision="float16" if on_gpu else "int8",
    )
    batch_size = int(env("WHISPER_BATCH_SIZE", "16"))
    if game:  # streamer and game in different languages: see bilingual.py
        transcription = bilingual.transcribe(transcriber, str(src), lang, game, batch_size)
    elif not tuned:
        # Another language than your usual one: word times from Whisper itself. The WhisperX
        # aligner's models drift for some languages (Japanese measured 3.3 s off on average,
        # up to 18 s: kanji outside its alphabet get guessed positions).
        transcription = bilingual.transcribe(transcriber, str(src), lang, None, batch_size, use_prompt=False)
    else:
        if prompt:
            pipe = transcriber._model  # WhisperX pipeline
            pipe.options = dataclasses.replace(pipe.options, initial_prompt=prompt)
        transcription = transcriber.transcribe(audio_file_path=str(src), iso6391_lang_code=lang,
                                               batch_size=batch_size)
    _save_transcript(cache, tag, transcription)
    return transcription


def _engine_of(tag: str) -> str:
    return "cohere" if tag.startswith("cohere") else "whisper"


def _saved_transcript(cache: Path, tag: str):
    """The saved transcript made with exactly these settings, or None. Each model's
    last transcript is also kept as transcript.<model>.json, so switching between
    Whisper and Cohere doesn't transcribe again."""
    import shutil
    model_file = cache.with_suffix(".model")
    cached = model_file.read_text().strip() if model_file.exists() else "unknown"
    if cache.exists() and cached != tag and cached != "unknown":  # keep the other model's copy
        other = cache.with_name(f"{cache.stem}.{_engine_of(cached)}.json")
        if not other.exists():
            shutil.copyfile(cache, other)
            other.with_suffix(".model").write_text(cached)
    keep = cache.with_name(f"{cache.stem}.{_engine_of(tag)}.json")
    if not (cache.exists() and cached == tag) and keep.exists() and keep.with_suffix(".model").exists()             and keep.with_suffix(".model").read_text().strip() == tag:
        shutil.copyfile(keep, cache)
        model_file.write_text(tag)
        cached = tag
    if cache.exists() and cached == tag:
        print(f"[clip] reusing saved transcript ({cache.name}, {tag})")
        return Transcription(JSONFile(str(cache)))
    if cache.exists():
        print(f"[clip] saved transcript was made with {cached}; redoing with {tag}")
    return None


def _save_transcript(cache: Path, tag: str, transcription) -> None:
    import shutil
    transcription.store_as_json_file(str(cache))
    cache.with_suffix(".model").write_text(tag)
    keep = cache.with_name(f"{cache.stem}.{_engine_of(tag)}.json")
    shutil.copyfile(cache, keep)
    keep.with_suffix(".model").write_text(tag)


def _facecam_box(video_dir: Path, manifest: dict, src: Path) -> str | None:
    """FACECAM_BOX=auto: find the facecam once per video, saved in the manifest."""
    if manifest.get("facecam_box"):
        return manifest["facecam_box"]
    box, why = facecam.detect(src)
    if box is None:
        print(f"[clip] facecam not found ({why}); using {DEFAULT_FACECAM_BOX}")
        return None
    print(f"[clip] facecam at {box} ({why})")
    manifest["facecam_box"] = box
    write_manifest(video_dir, manifest)
    return box


def process(video_dir: Path, top: int, redo: bool = False) -> list[dict]:
    video_dir = video_dir.resolve()
    manifest = read_manifest(video_dir)
    if redo:  # re-render: forget finished clips (transcript.json is kept)
        for c in manifest.get("clips", []):
            Path(c["file"]).unlink(missing_ok=True)
        manifest["clips"] = []
        write_manifest(video_dir, manifest)
    src = Path(manifest.get("source_file") or video_dir / "source.mp4").resolve()
    if not src.exists():
        raise SystemExit(f"No source video at {src}; run pipeline.fetch first")

    min_len = float(env("CLIP_MIN_SECONDS", "20"))
    max_len = float(env("CLIP_MAX_SECONDS", "75"))
    from .captions import LAYOUTS
    layout = env("LAYOUT", "split")
    if layout not in LAYOUTS:
        raise SystemExit(f"Unknown LAYOUT={layout}; use one of: {', '.join(LAYOUTS)}")
    lang = spoken_language()  # e.g. "en", "id"; None = autodetect
    device = env("CLIPSAI_DEVICE") or None  # "cuda" | "cpu" | None (auto)
    captions_on = env("CAPTIONS", "1") == "1"
    hf_token = env("PYANNOTE_AUTH_TOKEN", required=True) if layout == "track" else None
    find_ffmpeg()  # fail now, not after a long transcription

    transcription = _transcribe(src, video_dir / "transcript.json", lang, device)
    from .asr import engine
    transcriber = engine()  # a clip made from the other model's transcript is made again

    # all | streamer (only the streamer's voice) | split (game voices as separate subtitles)
    # | voices (everyone, each voice in its own color)
    speakers_mode = env("CAPTION_SPEAKERS", "streamer")
    is_streamer = voice_of = None
    video_people: list[str] = []
    if captions_on and speakers_mode != "all":
        speakers.prepare([video_dir])  # no-op when run.py already did all sections
        is_streamer = speakers.streamer_test(video_dir, transcription)
        if speakers_mode in ("voices", "colors"):
            # learn the voices of this video's streamer and the streamers tagged in it
            from . import voices as _voices
            from .enroll import prepare_video
            video_people = prepare_video(video_dir, manifest)
            here = [p for p in _voices.load_people() if p["id"] in video_people]
            voice_of = speakers.voice_test(video_dir, here)
    from .translate import target as caption_lang, translation_model
    # what the captions look like: a clip made with other settings is made again
    look = {"caption_lang": caption_lang() if captions_on else "",
            "translate_model": translation_model() if captions_on and caption_lang() else "",
            "caption_timing": f"speech-onsets-v1 lead={float(env('CAPTION_LEAD', '0.15')):g}"
            if captions_on else "",
            "voice_colors": f"people-{speakers_mode}" if speakers_mode in ("voices", "colors") and captions_on
            else ""}

    if manifest.get("exact_clip"):  # hand-picked range (fetch --ranges): keep all of it
        dur = float(manifest["duration"])
        picked = [{"start": 0.0, "end": dur, "text": _words_text(transcription, 0.0, dur)}]
    else:
        picked = pick_clips(transcription, top, min_len, max_len, manifest.get("peak_center"))
    print(f"[clip] {len(picked)} clip(s) to make", flush=True)  # the app's "N of M clips made"

    facecam_box = None
    if layout in ("split", "split-top") and env("FACECAM_BOX", "") == "auto":
        facecam_box = _facecam_box(video_dir, manifest, src)

    out_dir = video_dir / "clips"
    out_dir.mkdir(exist_ok=True)
    editor = MediaEditor()
    source = AudioVideoFile(str(src))
    # title typed for this range in Pick times (run.py --titles), shown over the first seconds
    clip_title = " ".join(str(manifest.get("clip_title") or "").split())
    # CLIP_TITLES=ollama: clips without a typed title get one written by a local
    # Ollama model from the clip's transcript (see titles.py)
    auto_titles = env("CLIP_TITLES", "") == "ollama" and not clip_title

    def same_title(c: dict) -> bool:
        if clip_title:
            return c.get("title_overlay", "") == clip_title and not c.get("title_auto")
        if auto_titles:
            return bool(c.get("title_auto"))  # keep the AI title it already has
        return not c.get("title_overlay")

    # clips made with captions on/off, another caption mode or title setting are rendered again
    # clips in other layouts stay: each layout is its own clip (and its own file)
    other_layouts = [c for c in manifest.get("clips", []) if c.get("layout", "split") != layout]
    results = [c for c in manifest.get("clips", [])
               if c.get("captions", True) == captions_on
               and (c.get("caption_speakers", "all") == speakers_mode or not captions_on)
               and c.get("transcriber", "whisper") == transcriber
               and c.get("caption_lang", "") == look["caption_lang"]
               and c.get("translate_model", "") == look["translate_model"]
               and c.get("caption_timing", "") == look["caption_timing"]
               and c.get("voice_colors", "") == look["voice_colors"]
               and c.get("layout", "split") == layout
               and same_title(c)]
    done_ids = {c["index"] for c in results}
    offset = float(manifest.get("section_start", 0))  # position inside the original video

    for i, p in enumerate(picked):
        if i in done_ids:
            continue
        start, end = p["start"], p["end"]
        raw = out_dir / f"clip_{i:02d}_raw.mp4"
        final = out_dir / (f"clip_{i:02d}_final.mp4" if layout == "split" else f"clip_{i:02d}_{layout}.mp4")
        print(f"[clip] #{i}: {start:.1f}s → {end:.1f}s ({layout} layout)")

        editor.trim(media_file=source, start_time=start, end_time=end,
                    trimmed_media_file_path=str(raw))

        layout_in = raw
        if layout == "track":
            vertical = out_dir / f"clip_{i:02d}_vertical.mp4"
            crops = resize(video_file_path=str(raw), pyannote_auth_token=hf_token,
                           aspect_ratio=(9, 16), device=device)
            editor.resize_video(
                original_video_file=AudioVideoFile(str(raw)),
                resized_video_file_path=str(vertical),
                width=crops.crop_width,
                height=crops.crop_height,
                segments=crops.to_dict()["segments"],
            )
            layout_in = vertical

        box = facecam_box
        if facecam_box:  # auto: the camera can move within a stream, so check this clip
            clip_box, why = facecam.detect(src, start, end, samples=20)
            if clip_box and clip_box != facecam_box:
                print(f"[clip] #{i}: facecam here at {clip_box} ({why})")
            box = clip_box or facecam_box

        # fallback name: the streamer's own words, not a game character's line
        title_text = clean_text(p["text"])
        if is_streamer:
            own = join_words([w.text.strip() for w in transcription.words if w.start_time is not None
                              and start <= w.start_time < end and is_streamer(w.start_time, w.end_time)
                              and w.text.strip()])
            title_text = clean_text(own) or title_text

        this_title = clip_title
        if auto_titles:
            this_title = _ai_title(clean_text(p["text"]), manifest)
            if this_title:
                print(f"[clip] #{i}: title (Ollama): {this_title}")

        if captions_on and voice_of:
            _voice_clip(layout_in, final, transcription, start, end, layout, box, this_title,
                        voice_of, video_dir, manifest, video_people)
        elif captions_on:
            add_captions(layout_in, caption_words(transcription), start, end, final, layout,
                         is_streamer, speakers_mode, box, this_title,
                         speech_turns=_speech_turns(video_dir))
        elif this_title:
            render(layout_in, final, layout, build_ass([], final.with_suffix(".ass"), "all", this_title, layout),
                   facecam_box=box)
        else:
            render(layout_in, final, layout, facecam_box=box)
        for tmp in {raw, layout_in}:
            tmp.unlink(missing_ok=True)

        results.append({
            "index": i,
            "file": str(final),
            "layout": layout,
            "captions": captions_on,
            "start": start,
            "end": end,
            "start_in_original": offset + start,
            "end_in_original": offset + end,
            "caption_speakers": speakers_mode,
            "transcriber": transcriber,
            **look,
            "text": clean_text(p["text"]),
            # your title names the clip (file name, post caption); else the streamer's words
            "caption": this_title or _caption_from_text(title_text),
            "title_overlay": this_title,
            "title_auto": bool(auto_titles and this_title),
            "posted": False,
        })
        manifest["clips"] = other_layouts + results
        write_manifest(video_dir, manifest)  # save after each clip so a crash loses little

    return results


def _voice_clip(layout_in: Path, final: Path, transcription, start: float, end: float, layout: str,
                box, title: str, voice_of, video_dir: Path, manifest: dict, people: list[str]) -> None:
    """CAPTION_SPEAKERS=voices: render the clip without captions (the base), keep its
    words and voices, then burn the captions colored by who's speaking (voices.py),
    so a correction later only re-burns the captions."""
    import json as _json

    from . import voices
    from .captions import lead_words, smooth_voices, snap_to_speech, words_in_range
    from .export import _video_meta
    from .translate import translate_words
    shift = float(env("CAPTION_OFFSET", "0"))
    names = {f"p:{p['id']}": p["name"] for p in voices.load_people()}
    source_words = words_in_range(caption_words(transcription), start - shift,
                                  end - shift, None, voice_of)
    source_words = lead_words(source_words, float(env("CAPTION_LEAD", "0.15")))
    turns = [(max(0.0, t[0] - start), t[1] - start)
             for t in _speech_turns(video_dir) if t[1] > start and t[0] < end]
    words = smooth_voices(translate_words(snap_to_speech(source_words, turns),
                                          title=str(manifest.get("title") or ""), names=names))
    render(layout_in, voices.base_file(final), layout, facecam_box=box)
    data = {"channel": _video_meta(manifest, video_dir)[0], "layout": layout, "title": title,
            "words": [{"text": w.text, "start": round(w.start, 3), "end": round(w.end, 3), "voice": w.voice}
                      for w in words],
            "voices": voices.summarize(words, speakers.voice_prints(video_dir, start, end,
                                                                     [p for p in voices.load_people() if p["id"] in people])), "overrides": {},
            "people": people, "style": "colors" if env("CAPTION_SPEAKERS") == "colors" else "rows"}
    voices.data_file(final).write_text(_json.dumps(data, ensure_ascii=False), encoding="utf-8")
    voices.burn(final)
    for v in voices.resolve(data, voices.load_people()):
        print(f"[voices] {v['name']}: {v['seconds']:.0f} s", flush=True)


def _ai_title(text: str, manifest: dict) -> str:
    """A title from a local Ollama model, or "" (with a warning) if it can't run:
    a missing title never stops the clip. The model is unloaded right after
    (keep_alive 0) so its GPU memory is free again for Whisper and the render."""
    if not text:
        return ""
    from .titles import ollama_title
    try:
        return ollama_title(text[:4000], manifest.get("title") or "",
                            manifest.get("channel") or manifest.get("uploader") or "",
                            keep_alive=0)
    except RuntimeError as e:
        print(f"[clip] no AI title: {e}")
        return ""


def main() -> None:
    load_env()
    ap = argparse.ArgumentParser()
    ap.add_argument("video_dir", type=Path)
    ap.add_argument("--top", type=int, default=int(env("CLIPS_PER_VIDEO", "5")))
    ap.add_argument("--redo", action="store_true",
                    help="re-render this video's clips (reuses the saved transcript)")
    a = ap.parse_args()
    for c in process(a.video_dir, a.top, a.redo):
        print(f"  {c['file']}  — {c['caption']}")


if __name__ == "__main__":
    main()
