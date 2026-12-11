"""Local web app for the pipeline: paste a URL, pick peaks / time ranges / whole
video, watch progress, preview the finished clips. Never publishes.

Usage:
    python -m pipeline.app            # opens http://127.0.0.1:8765 in your browser
    python -m pipeline.app --port 9000 --no-browser

Runs `python -m pipeline.run ... --skip-publish` in a child process (one job at a
time) and reads its log lines to work out progress. Only listens on 127.0.0.1.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import mimetypes
import os
import re
import signal
import shutil
import subprocess
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from .common import ROOT, env, load_env
from .export import library_root
from .fetch import parse_ranges

PAGE = Path(__file__).with_name("app.html")
SERVER_VERSION = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


def telegram_ready() -> bool:
    from .telegram_delivery import destinations
    load_env()
    return any(token and chat for token, chat in destinations().values())


class Job:
    """The one pipeline run the app manages."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.proc: subprocess.Popen | None = None
        self.lines: list[str] = []
        self.times: list[float] = []  # when each log line arrived (for the time-left estimate)
        self.sections = 1
        self.mode = ""
        self.started = 0.0
        self.finished = 0.0
        self.exit_code: int | None = None
        self.cancelled = False
        self.last: tuple | None = None  # how the last clipping/join job was started
        self.combine = False

    def retry(self) -> None:
        if self.last is None:
            raise ValueError("There's no clipping job to run again.")
        if self.running:
            raise ValueError("A job is already running.")
        self.start(*self.last)

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def start(self, args: list[str], sections: int, mode: str, settings: dict[str, str],
              module: str = "pipeline.run") -> None:
        # clipping jobs never publish; publishing is its own job (module pipeline.publish)
        extra = ["--skip-publish"] if module == "pipeline.run" else []
        cmd = [sys.executable, "-u", "-m", module, *args, *extra]
        kwargs: dict = {}
        if sys.platform == "win32":
            kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            kwargs["start_new_session"] = True  # so cancel can kill ffmpeg children too
        # settings override .env for this job (load_env never overwrites the environment)
        environ = {**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8",
                   "HF_HUB_DISABLE_SYMLINKS_WARNING": "1", **settings}
        if module in ("pipeline.run", "pipeline.combine"):
            environ["TG_JOB_DELIVERY"] = "0"  # manual sends require an explicit set profile
        with self.lock:
            if self.running:
                raise ValueError("A job is already running.")
            # clipping and joining can run again as they were; the next run reuses the
            # downloads, transcripts and voices the failed one already saved
            self.last = ((list(args), sections, mode, dict(settings), module)
                         if module in ("pipeline.run", "pipeline.combine") else None)
            self.combine = "--combine" in args
            self.lines = [f"$ {' '.join(cmd[2:])}"]
            self.times = [time.time()]
            self.sections, self.mode = sections, mode
            self.started, self.finished = time.time(), 0.0
            self.exit_code, self.cancelled = None, False
            self.proc = subprocess.Popen(cmd, cwd=ROOT, env=environ, stdout=subprocess.PIPE,
                                         stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                                         errors="replace", bufsize=1, **kwargs)
        threading.Thread(target=self._read, args=(self.proc,), daemon=True).start()

    def _read(self, proc: subprocess.Popen) -> None:
        for line in proc.stdout:
            # tqdm redraws with \r; keep only the latest state of the line
            line = line.rstrip("\n").split("\r")[-1].rstrip()
            if line:
                with self.lock:
                    self.lines.append(line)
                    self.times.append(time.time())
        proc.wait()
        with self.lock:
            self.exit_code = proc.returncode
            self.finished = time.time()

    def cancel(self) -> None:
        proc = self.proc
        if not proc or proc.poll() is not None:
            return
        self.cancelled = True
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True)
        else:
            os.killpg(proc.pid, signal.SIGTERM)

    def status(self, since: int) -> dict:
        with self.lock:
            lines, times = list(self.lines), list(self.times)
            state = ("running" if self.running else
                     "idle" if self.proc is None else
                     "cancelled" if self.cancelled else
                     "done" if self.exit_code == 0 else "failed")
            end = self.finished or time.time()
            return {
                "state": state,
                "elapsed": round(end - self.started) if self.started else 0,
                "lines": lines[since:],
                "next": len(lines),
                "can_retry": self.last is not None and state in ("failed", "cancelled"),
                "steps": steps(lines, self.sections, self.mode, state, self.combine),
                **progress(lines, self.sections, self.mode, state, times),
            }


# Each clipping job goes through these steps; the log line that starts each one.
STEPS = [("download", "Download"), ("voices", "Voices"), ("transcribe", "Transcribe"),
         ("render", "Render"), ("save", "Save"), ("join", "Join")]


def _step_of(line: str) -> str | None:
    if line.startswith("[fetch] "):
        return "download"
    if line.startswith("[speakers] finding voices"):
        return "voices"
    if line.startswith(("[clip] transcribing", "[clip] reusing saved", "[clip] Whisper model",
                        "[clip] loading CohereLabs", "[clip] Cohere Transcribe")):
        return "transcribe"
    if line.startswith(("[clip] #", "[render] ")):
        return "render"
    if line.startswith("[export] ") and not line.startswith("[export] library"):
        return "save"
    if line.startswith("[combine] "):
        return "join"
    return None


def steps(lines: list[str], sections: int, mode: str, state: str, combine: bool) -> list[dict]:
    """The steps of a clipping job, each done / running / failed / waiting / skipped,
    with 'n of N' for the steps that repeat per section. Empty for other jobs."""
    if mode not in ("peaks", "ranges", "whole", "join"):
        return []
    if mode == "join":
        wanted = ["join"]
    else:
        wanted = ["download", "voices", "transcribe", "render", "save"] + (["join"] if combine else [])
    seen: set[str] = set()
    current = None
    counts = {"transcribe": 0, "save": 0}
    for line in lines:
        step = _step_of(line)
        if step is None:
            continue
        seen.add(step)
        current = step
        if line.startswith(("[clip] transcribing", "[clip] reusing saved")):
            counts["transcribe"] += 1
        elif step == "save" and line.endswith((".mp4", "no finished clips")):
            counts["save"] += 1
    order = wanted
    at = order.index(current) if current in order else -1
    out = []
    for i, key in enumerate(order):
        if state == "done":
            st = "done" if key in seen or key != "voices" else "skipped"
        elif i < at:
            st = "done" if key in seen or key != "voices" else "skipped"
        elif i == at:
            st = {"running": "running", "failed": "failed", "cancelled": "stopped"}.get(state, "done")
        else:
            st = "waiting"
        if state == "failed" and at == -1 and i == 0:
            st = "failed"  # failed before the first step even started (bad link, etc.)
        label = dict(STEPS)[key]
        if key in counts and mode != "whole" and sections > 1 and st in ("running", "failed", "stopped"):
            label += f" {max(1, counts[key])}/{sections}"
        out.append({"key": key, "label": label, "state": st})
    return out


def publish_progress(lines: list[str], total: int, state: str) -> dict:
    """Progress of a publish job: one '[publish] <clip_id> -> …' (or '…; skipped') line per clip."""
    sent = sum(bool(re.match(r"\[publish\] \S+@\d+\S* -> ", ln)) for ln in lines)
    skipped = sum(ln.startswith("[publish] ") and ln.endswith("skipped") for ln in lines)
    error = next((ln for ln in reversed(lines) if ln.startswith(("Postiz ", "Can't update"))
                  or re.match(r"\w+(Error|Exception): ", ln)), "")
    stage = f"Sending clip {min(total, sent + skipped + 1)} of {total} to Postiz"
    if state == "done":
        stage = f"Done: {sent} clip(s) sent to Postiz" + (f", {skipped} skipped (see log)" if skipped else "")
    elif state == "cancelled":
        stage = "Cancelled"
    elif state == "failed":
        stage = "Failed, see the log below"
        error = error or (lines[-1] if lines else "")
    pct = 100 if state == "done" else min(99, round(100 * (sent + skipped) / max(1, total)))
    return {"stage": stage, "percent": pct, "model": "", "clips": [], "error": error}


def _eta(t0: float | None, done0: float, done: float, total: float, now: float) -> int | None:
    """Seconds left, from how fast the work has gone since t0 (None until it can tell)."""
    if t0 is None or done <= done0 or now - t0 < 15 or done >= total:
        return None
    rate = (done - done0) / (now - t0)
    return round((total - done) / rate)


def progress(lines: list[str], sections: int, mode: str, state: str,
             times: list[float] | None = None) -> dict:
    """Turn the pipeline's log into a stage label, a 0-100 bar, the clips so far,
    how many clips are made (of how many) and an estimate of the time left.

    Per section the log goes: [fetch] (all downloads first), then for each one
    [clip] transcribing -> [clip] #N (render) -> [export]. Weights: download 1,
    transcribe 1, render + export 2. The time left is measured from the first
    transcription on: downloads and loading Whisper would make the start look slow.
    """
    if mode == "publish":
        return publish_progress(lines, sections, state)
    if mode == "telegram":
        count = sum(line.startswith("[telegram] delivered ") for line in lines)
        stage = f"Telegram · {count}/{sections} clips delivered"
        if state == "running" and count == sections:
            stage += " · sending calendar"
        return {"stage": stage, "percent": 100 if state == "done" else min(99, 100 * count // max(1, sections)),
                "model": "", "clips": [], "error": lines[-1] if state == "failed" and lines else ""}
    if mode == "join":  # joining clips already in the library
        out = next((ln.removeprefix("[combine] ").strip() for ln in lines
                    if ln.startswith("[combine] ") and ln.endswith(".mp4")), "")
        err = next((ln for ln in reversed(lines) if ln.startswith("[combine] tick") or
                    re.match(r"\w+(Error|Exception): ", ln)), "")
        stage = {"done": "Done — joined video saved and added to Publish", "cancelled": "Cancelled",
                 "failed": "Failed — see the log below"}.get(state, "Joining the clips into one video")
        return {"stage": stage, "percent": 100 if state == "done" else 50, "model": "",
                "clips": [out] if out and state == "done" else [],
                "error": (err or (lines[-1] if lines else "")) if state == "failed" else ""}
    downloads = transcribes = renders = exports = 0
    model, clips, stage, error, joined = "", [], "Starting…", "", []
    times = times if times and len(times) == len(lines) else [time.time()] * len(lines)
    to_make = 0            # whole video: clips the AI picked (from "[clip] N clip(s) to make")
    cuts = 0               # whole video: "[clip] #N" lines (one per clip being made)
    t0 = None              # when the first transcription started
    done0 = 0.0
    cut_t0 = cut_last = None  # whole video: when the first and the latest clip started
    for ln, at in zip(lines, times):
        if (ln.startswith("[clip] transcribing") or ln.startswith("[clip] reusing saved")) and t0 is None:
            t0 = at
            done0 = sections  # all downloads are done by then
        if m := re.match(r"\[clip\] (\d+) clip\(s\) to make", ln):
            to_make += int(m.group(1))
        if ln.startswith("[clip] #"):
            cuts += 1
            cut_t0 = cut_t0 or at
            cut_last = at
        if m := re.match(r"\[fetch\] (peak|range) (\d+)", ln):
            downloads = int(m.group(2))
            stage = f"Downloading {m.group(1)} {m.group(2)} of {sections}"
        elif ln.startswith("[fetch] ") and mode == "whole":
            downloads = 1
        elif ln.startswith("[speakers] finding voices"):
            stage = "Telling the streamer's voice apart from the game"
        elif ln.startswith("[clip] transcribing") or ln.startswith("[clip] reusing saved"):
            transcribes += 1
            stage = f"Transcribing section {transcribes} of {sections}"
        elif m := re.match(r"\[clip\] Whisper model: (.+)", ln):
            model = m.group(1)
            stage = f"Transcribing section {transcribes} of {sections} (Whisper {model})"
        elif ln.startswith("[clip] loading CohereLabs"):
            stage = f"Transcribing section {transcribes} of {sections} (loading Cohere Transcribe 2.0)"
        elif m := re.match(r"\[clip\] Cohere Transcribe: (\d+) of (\d+)", ln):
            stage = (f"Transcribing section {transcribes} of {sections} "
                     f"(Cohere Transcribe 2.0, {m.group(1)} of {m.group(2)} pieces)")
        elif ln.startswith("[clip] #"):
            renders = transcribes
            stage = f"Cutting, laying out and captioning section {transcribes} of {sections}"
        elif ln.startswith("[export] ") and not ln.startswith("[export] library"):
            exports = transcribes
            if ln.endswith(".mp4"):
                clips.append(ln.removeprefix("[export] ").strip())
        elif ln.startswith("[combine] joining"):
            stage = "Joining the clips into one video" if not joined else f"Joining video {len(joined) + 1}"
        elif ln.startswith("[combine] ") and ln.endswith(".mp4"):
            joined.append(ln.removeprefix("[combine] ").strip())
        elif ln.startswith("[telegram] "):
            stage = "Delivering finished clips to Telegram"
        elif ln.startswith("ERROR") or re.match(r"\w+(Error|Exception): ", ln):
            error = ln
    if transcribes:
        downloads = sections  # all downloads happen before the first transcription
    # a section is transcribed once its render starts (or it exported with no clip)
    done = downloads + max(renders, exports) + exports * 2
    pct = 100 if state == "done" else min(99, round(100 * done / (sections * 4)))
    if state == "done":
        made = len(clips) + len(joined)
        stage = f"Done — {made} video(s) in your Clipping folder"
    else:
        made = len(clips)
    if state == "done" and joined:
        clips = [*joined, *clips]
    elif state == "cancelled":
        stage = "Cancelled"
    elif state == "failed":
        stage = "Failed — see the log below"
        error = error or (lines[-1] if lines else "")
    # clips made so far, of how many: one per section for Most replayed / Pick times;
    # a whole video makes as many as the AI picks (known once it has picked them)
    if mode == "whole" and state == "running":
        made = max(made, cuts - 1)  # its clips are exported at the end; each new cut means one more done
    total_clips = sections if mode in ("peaks", "ranges") else (to_make or None)
    eta = None
    if state == "running":
        now = time.time()
        if mode == "whole" and to_make:
            # the bar moves per clip; the time left comes from how long each finished clip took
            pct = min(99, 50 + round(50 * max(0, cuts - 1) / to_make))
            if cuts >= 2:
                per = (cut_last - cut_t0) / (cuts - 1)
                eta = round(per * (to_make - cuts) + max(0.0, per - (now - cut_last)))
        else:
            eta = _eta(t0, done0, done, sections * 4, now)
    return {"stage": stage, "percent": pct, "model": model, "clips": clips, "error": error,
            "made": made, "total_clips": total_clips, "eta": eta}


JOB = Job()


class Finder:
    """Works out other clippers' clip sources one at a time in the background
    (each takes a few seconds to a minute), so the page stays responsive."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.queue: list[tuple[str, str, bool]] = []   # (clip id, streamer channel, refresh)
        self.current = ""
        self.step = ""
        self.errors: dict[str, str] = {}
        self.thread: threading.Thread | None = None

    def add(self, ids: list[str], streamer_url: str, refresh: bool) -> None:
        with self.lock:
            waiting = {q[0] for q in self.queue} | {self.current}
            for vid in ids:
                if re.fullmatch(r"[\w-]{11}", vid) and vid not in waiting:
                    self.queue.append((vid, streamer_url, refresh))
                    self.errors.pop(vid, None)
            if not (self.thread and self.thread.is_alive()):
                self.thread = threading.Thread(target=self._run, daemon=True)
                self.thread.start()

    def _log(self, msg: str) -> None:
        self.step = msg.strip()

    def _run(self) -> None:
        from .discover import find_source_cached
        while True:
            with self.lock:
                if not self.queue:
                    self.current = self.step = ""
                    return
                vid, streamer_url, refresh = self.queue.pop(0)
                self.current = vid
            try:
                find_source_cached(vid, streamer_url, refresh, self._log)
            except Exception as e:  # noqa: BLE001  YouTube refused, network
                self.errors[vid] = str(e)[:300]

    def results(self, ids: list[str]) -> dict:
        from .discover import CACHE
        out = {}
        for vid in ids:
            path = CACHE / "sources" / f"{vid}.json"
            if vid == self.current:
                out[vid] = {"state": "working", "step": self.step}
            elif any(q[0] == vid for q in self.queue):
                out[vid] = {"state": "queued"}
            elif vid in self.errors:
                out[vid] = {"state": "error", "error": self.errors[vid]}
            elif path.exists():
                out[vid] = {"state": "done", **json.loads(path.read_text(encoding="utf-8"))}
        return {"results": out, "busy": bool(self.current or self.queue), "queued": len(self.queue)}


FINDER = Finder()


class SourceScan:
    """Finds the clips made from one source video, in the background (a minute or
    two: every candidate clip's captions are read once, then cached)."""

    def __init__(self) -> None:
        self.video_id = ""
        self.step = ""
        self.error = ""
        self.thread: threading.Thread | None = None

    @property
    def busy(self) -> bool:
        return bool(self.thread and self.thread.is_alive())

    def start(self, video_id: str, clipper_urls: list[str], refresh: bool) -> None:
        from .discover import CACHE
        if self.busy:
            return
        self.video_id, self.step, self.error = video_id, "starting", ""
        path = CACHE / "fromsource" / f"{video_id}.json"
        if path.exists() and not refresh and time.time() - path.stat().st_mtime < 12 * 3600:
            self.step = ""
            return

        def run() -> None:
            from .discover import clips_from_source
            try:
                r = clips_from_source(video_id, clipper_urls, log=lambda m: setattr(self, "step", m))
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps(r, ensure_ascii=False), encoding="utf-8")
            except Exception as e:  # noqa: BLE001  YouTube refused, no captions
                self.error = str(e)[:300]
            self.step = ""

        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()

    def status(self, video_id: str) -> dict:
        from .discover import CACHE
        path = CACHE / "fromsource" / f"{video_id}.json"
        if self.busy and self.video_id == video_id:
            return {"state": "working", "step": self.step}
        if self.error and self.video_id == video_id:
            return {"state": "error", "error": self.error}
        if path.exists():
            return {"state": "done", **json.loads(path.read_text(encoding="utf-8"))}
        return {"state": "busy" if self.busy else "none", "step": self.step}


SOURCE_SCAN = SourceScan()


class TikTokSourceScan:
    """Finds likely YouTube sources for a TikTok clip in a background worker."""

    def __init__(self) -> None:
        self.video_id = ""
        self.step = ""
        self.error = ""
        self.thread: threading.Thread | None = None

    @property
    def busy(self) -> bool:
        return bool(self.thread and self.thread.is_alive())

    def start(self, video_id: str, url: str, streamer_url: str, refresh: bool) -> None:
        from .discover import CACHE, _channel_url
        if self.busy:
            return
        self.video_id, self.step, self.error = video_id, "starting", ""
        path = CACHE / "tiktoksource" / f"{video_id}.json"
        source_channel = _channel_url(streamer_url) if streamer_url else ""
        if path.exists() and not refresh:
            try:
                cached = json.loads(path.read_text(encoding="utf-8"))
                if cached.get("source_channel") == source_channel:
                    self.step = ""
                    return
            except (OSError, ValueError):
                pass

        def run() -> None:
            from .discover import tiktok_source
            try:
                result = tiktok_source(url, streamer_url, log=lambda m: setattr(self, "step", m))
                result["source_channel"] = source_channel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
            except Exception as e:  # noqa: BLE001  yt-dlp / Whisper / source search
                self.error = str(e)[:300]
            self.step = ""

        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()

    def status(self, video_id: str) -> dict:
        from .discover import CACHE
        path = CACHE / "tiktoksource" / f"{video_id}.json"
        if self.busy and self.video_id == video_id:
            return {"state": "working", "step": self.step}
        if self.error and self.video_id == video_id:
            return {"state": "error", "error": self.error}
        if path.exists():
            return {"state": "done", **json.loads(path.read_text(encoding="utf-8"))}
        return {"state": "busy" if self.busy else "none", "step": self.step}


TIKTOK_SCAN = TikTokSourceScan()


def earlier_clips(video_id: str) -> dict:
    """Clips of this video already in the Clipping library, from clips.csv, counting
    only files that still exist (deleted clips don't count), plus joined videos."""
    from .export import read_sheet

    root = library_root()
    clips, folders = [], set()
    for row in read_sheet(root / "clips.csv"):
        vid, _, at = (row.get("clip_id") or "").partition("@")
        path = root / (row.get("file") or "")
        if vid != video_id or not row.get("file") or not path.is_file():
            continue
        folders.add(path.parent)
        from .export import moment_start
        start = moment_start(row.get("clip_id") or "")
        if start is None:
            continue  # a joined video ("@358j1a2b3c"), not one moment
        clips.append({"start": start, "duration": float(row.get("duration_s") or 0),
                      "caption": row.get("caption") or path.stem, "file": row["file"]})
    clips.sort(key=lambda c: c["start"])
    joined = sorted(str(f.relative_to(root)) for d in folders for f in d.iterdir()
                    if f.suffix == ".mp4" and re.search(r" - (all clips|joined( \w+)?( \d+)?)( \([a-z-]+\))?$", f.stem))
    return {"clips": clips, "joined": joined}


# --- Publish (Postiz) ----------------------------------------------------------

def postiz_channels() -> dict:
    """Connected Postiz channels (a read-only API call; nothing is posted)."""
    if not env("POSTIZ_API_KEY"):
        return {"configured": False, "channels": []}
    from .publish import SUPPORTED, Postiz
    try:
        items = Postiz().integrations()
    except SystemExit as e:  # Postiz returned an error (bad key, rate limit)
        return {"configured": True, "channels": [], "error": str(e)}
    except Exception as e:  # noqa: BLE001  network
        return {"configured": True, "channels": [], "error": f"Can't reach Postiz: {e!s:.200}"}
    return {"configured": True, "channels": [
        {"id": i.get("id"), "platform": i.get("identifier"), "name": i.get("name") or i.get("profile"),
         "disabled": bool(i.get("disabled")), "supported": i.get("identifier") in SUPPORTED}
        for i in items]}


def _accounts_file() -> Path:
    from .export import ensure_library
    return ensure_library() / "accounts.json"


def load_accounts() -> dict[str, dict]:
    """Account sets from accounts.json: {name: {"ids": [Postiz channel ids],
    "streamers": [source channels this set is for, e.g. "Windah Basudara"]}}."""
    from .cloud_store import configured, read_collection
    data = (read_collection("accounts") if configured() else
            json.loads(_accounts_file().read_text(encoding="utf-8-sig")))
    return {k: {"ids": list(v.get("postiz_integration_ids", [])),
                "streamers": list(v.get("for_channels", [])),
                "hashtags": list(v.get("hashtags", [])),
                "account_ids": list(v.get("account_ids", [])),
                "telegram_bot": str(v.get("telegram_bot", ""))}
            for k, v in data.items() if not k.startswith("_") and k != "ExampleAccount"}


def load_social_accounts() -> list[dict]:
    from .cloud_store import configured, read_collection

    data = read_collection("accounts") if configured() else json.loads(_accounts_file().read_text(encoding="utf-8-sig"))
    rows = data.get("_social_accounts", {}).get("items", [])
    return [r for r in rows if isinstance(r, dict) and r.get("platform") in {"youtube", "tiktok"}]


def save_social_accounts(rows: list[dict]) -> None:
    from .cloud_store import configured, read_collection, replace_collection

    if not isinstance(rows, list) or len(rows) > 100:
        raise ValueError("Save up to 100 accounts.")
    clean, seen = [], set()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Invalid account.")
        platform = str(row.get("platform", "")).lower()
        name = " ".join(str(row.get("name", "")).split())[:100]
        handle = " ".join(str(row.get("handle", "")).split())[:200]
        identifier = str(row.get("id", "")).strip()
        if platform not in {"youtube", "tiktok"} or not name or not re.fullmatch(r"[a-zA-Z0-9_-]{8,80}", identifier) or identifier in seen:
            raise ValueError("Each account needs a platform, name, and unique ID.")
        seen.add(identifier)
        clean.append({"id": identifier, "platform": platform, "name": name, "handle": handle})
    cloud = configured()
    data = read_collection("accounts") if cloud else json.loads(_accounts_file().read_text(encoding="utf-8-sig"))
    data["_social_accounts"] = {"items": clean}
    valid_ids = {row["id"] for row in clean}
    for name, profile in data.items():
        if not name.startswith("_") and isinstance(profile, dict) and "account_ids" in profile:
            profile["account_ids"] = [i for i in profile["account_ids"] if i in valid_ids]
    if cloud:
        replace_collection("accounts", data)
    else:
        _accounts_file().write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def save_accounts(accounts: dict[str, dict]) -> None:
    from .cloud_store import configured, read_collection, replace_collection
    cloud = configured()
    path = _accounts_file() if not cloud else None
    data = read_collection("accounts") if cloud else json.loads(path.read_text(encoding="utf-8-sig"))
    keep = {k: v for k, v in data.items() if k.startswith("_")}  # metadata and local how-to note
    social_ids = {row["id"] for row in load_social_accounts()}
    for name, acct in accounts.items():
        name = " ".join(str(name).split())
        if name and not name.startswith("_") and ";" not in name:
            if isinstance(acct, list):  # older shape: just the channel ids
                acct = {"ids": acct}
            tags = acct.get("hashtags", [])
            if isinstance(tags, str):
                tags = tags.split()
            tags = ["#" + t.lstrip("#") for t in (str(t).strip() for t in tags) if t.lstrip("#")]
            keep[name] = {"postiz_integration_ids": [str(i) for i in acct.get("ids", [])],
                          "for_channels": [str(s) for s in acct.get("streamers", [])],
                          "hashtags": tags,
                          "account_ids": [str(i) for i in acct.get("account_ids", []) if str(i) in social_ids],
                          "telegram_bot": str(acct.get("telegram_bot", "")).strip()[:100]}
    if cloud:
        replace_collection("accounts", keep)
    else:
        path.write_text(json.dumps(keep, indent=2, ensure_ascii=False), encoding="utf-8")


# --- saved edits: snapshots of the Clip a video form, to go back to later -------
EDITS_KEEP_AUTO = 30  # "used for clips" snapshots kept (yours are kept until you delete them)


def _edits_path() -> Path:
    return library_root() / "edits.json"


def load_edits() -> list[dict]:
    from .cloud_store import configured, read_collection
    if configured():
        return sorted(read_collection("edits").values(), key=lambda e: e.get("saved", 0), reverse=True)
    try:
        data = json.loads(_edits_path().read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def _write_edits(edits: list[dict]) -> None:
    from .cloud_store import configured, replace_collection
    if configured():
        replace_collection("edits", {str(e["id"]): e for e in edits})
        return
    path = _edits_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(edits, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def save_edit(name: str, edit: dict, auto: bool = False) -> dict:
    """Store a snapshot of the form (the page's draft) under a name, newest first."""
    if not isinstance(edit, dict) or len(json.dumps(edit)) > 500_000:
        raise ValueError("That edit can't be saved.")
    edits = load_edits()
    item = {"id": f"{int(time.time() * 1000)}", "name": " ".join(str(name).split())[:100] or "Edit",
            "auto": auto, "saved": time.time(), "edit": edit}
    if auto and _edit_video(edit):  # one "used for clips" entry per video: the latest replaces it
        edits = [e for e in edits if not (e.get("auto") and _edit_video(e.get("edit")) == _edit_video(edit))]
    edits.insert(0, item)
    autos = [e for e in edits if e.get("auto")]
    drop = {e["id"] for e in autos[EDITS_KEEP_AUTO:]}
    edits = [e for e in edits if e["id"] not in drop]
    _write_edits(edits)
    return item


def rename_edit(edit_id: str, name: str) -> dict:
    """Rename a saved edit without changing its snapshot or saved date."""
    name = " ".join(str(name or "").split())[:100]
    if not name:
        raise ValueError("Enter a name for this edit.")
    edits = load_edits()
    item = next((e for e in edits if e.get("id") == str(edit_id)), None)
    if not item:
        raise ValueError("That saved edit is gone. Refresh the list and try again.")
    item["name"] = name
    _write_edits(edits)
    return item


def delete_edit(edit_id: str) -> None:
    delete_edits([edit_id])


def delete_edits(ids) -> int:
    """Delete several saved edits at once; returns how many were removed."""
    if not isinstance(ids, list) or not all(isinstance(i, str) and re.fullmatch(r"[0-9A-Za-z_-]{1,40}", i) for i in ids):
        raise ValueError("Those saved edits can't be deleted.")
    gone = set(ids)
    edits = load_edits()
    keep = [e for e in edits if str(e.get("id")) not in gone]
    if len(keep) != len(edits):
        _write_edits(keep)
    return len(edits) - len(keep)


def _edit_video(edit) -> str:
    """The video an edit is for (its id when the link has one), to tell edits of one video apart."""
    edit = edit if isinstance(edit, dict) else {}
    url = str(edit.get("url") or "").strip()
    m = re.search(r"(?:v=|youtu\.be/|/live/|/shorts/)([\w-]{11})", url)
    return m.group(1) if m else url


def edit_signature(edit) -> str:
    """Same video and same ranges: the same edit, whatever it's called."""
    edit = edit if isinstance(edit, dict) else {}
    return hashlib.sha1(json.dumps([_edit_video(edit), edit.get("ranges") or []], sort_keys=True,
                                   ensure_ascii=False).encode("utf-8")).hexdigest()[:16]


_last_sync = 0.0


def sync_postiz() -> dict:
    """Bring clips.csv in line with Postiz (drafts you deleted there become
    ready again; approved ones show scheduled/posted). At most every 30 s, and
    never while a job runs (a send in progress writes clips.csv itself)."""
    global _last_sync
    if JOB.running or time.time() - _last_sync < 30:
        return {}
    _last_sync = time.time()
    from .publish import sync_statuses
    try:
        n = sync_statuses(library_root() / "clips.csv")
    except (Exception, SystemExit) as e:  # noqa: BLE001  Postiz down, rate limit, csv open in Excel
        return {"sync_error": f"Couldn't check Postiz for changes: {str(e)[:200]}"}
    return {"synced": n} if n else {}


def post_preview(clip_id: str, sets: list[str], caption: str | None = None) -> dict:
    """The YouTube description and TikTok/Instagram caption a clip would be posted
    with, for the chosen account sets (their brand hashtags)."""
    from .describe import post_text, video_details
    from .export import read_sheet
    row = next((r for r in read_sheet(library_root() / "clips.csv") if r.get("clip_id") == clip_id), None)
    if not row:
        raise ValueError(f"No clip {clip_id} in clips.csv")
    accounts = load_accounts()
    brand = [t for n in sets if n in accounts for t in accounts[n].get("hashtags", [])]
    from .telegram_delivery import youtube_tags
    title = caption if caption is not None else row.get("caption", "")
    details = video_details(clip_id.split("@")[0])
    from .combine import with_chapters
    return {"youtube": with_chapters(clip_id, post_text("youtube", clip_id, title, row.get("source_url", ""), brand)),
            "short": post_text("short", clip_id, title, row.get("source_url", ""), brand),
            "youtube_title": title[:100], "youtube_tags": youtube_tags(details, row.get("channel"), brand),
            "details": details}


def set_video_game(video_id: str, game: str, short: str, hashtag: str) -> dict:
    """Correct the game the post text uses for one source video."""
    from .describe import video_details
    from .common import WORK
    details = video_details(video_id)
    details.update(game=game.strip(), short=short.strip(),
                   hashtag=re.sub(r"[^A-Za-z0-9]", "", hashtag or short or game)[:30])
    (WORK / "_meta" / f"{video_id}.json").write_text(json.dumps(details, ensure_ascii=False, indent=2),
                                                     encoding="utf-8")
    return details


def library_clips() -> list[dict]:
    """clips.csv rows whose file still exists, newest video first."""
    from .cloud_store import configured, replace_collection
    from .export import mark_on_pc, read_sheet
    root = library_root()
    every = read_sheet(root / "clips.csv")
    if configured() and mark_on_pc(every):
        # Files deleted outside the app: keep the companion site's list in step.
        replace_collection("clips", {r["clip_id"]: r for r in every})
    rows = [r for r in every if r.get("file") and (root / r["file"]).is_file()]
    rows.sort(key=lambda r: (r.get("video_date", ""), r.get("video_title", ""),
                             -int(re.match(r"\d*", (r.get("clip_id") or "@0").partition("@")[2]).group() or 0)),
              reverse=True)
    return [{k: r.get(k, "") for k in ("clip_id", "caption", "account", "status", "channel", "video_title",
                                        "video_date", "start_in_video", "duration_s", "file", "posted_at")}
            for r in rows]


def update_clips(updates: list[dict]) -> None:
    """Save caption / account / status edits from the app into clips.csv."""
    from .export import read_sheet, write_sheet
    path = library_root() / "clips.csv"
    rows = read_sheet(path)
    by_id = {r["clip_id"]: r for r in rows}
    for u in updates:
        row = by_id.get(u.get("clip_id"))
        if not row:
            continue
        for k in ("caption", "account", "status"):
            if k in u:
                row[k] = " ".join(str(u[k]).split())
    write_sheet(path, rows)


# video id -> (direct URL of a single file with picture and sound, headers, time found).
# YouTube's links expire after a few hours, so they're looked up again after 4.
_streams: dict[str, tuple[str, dict, float]] = {}
_stream_errors: dict[str, str] = {}


def _remember_stream(info: dict) -> None:
    both = [f for f in info.get("formats") or []
            if f.get("vcodec") not in (None, "none") and f.get("acodec") not in (None, "none")
            and str(f.get("protocol", "")).startswith("http") and f.get("url")]
    if both:  # the best of them (usually 360p "18")
        f = max(both, key=lambda f: (f.get("ext") == "mp4", f.get("height") or 0))
        _streams[info["id"]] = (f["url"], dict(f.get("http_headers") or {}), time.time())


def stream_source(video_id: str) -> tuple[str, dict]:
    hit = _streams.get(video_id)
    if not hit or time.time() - hit[2] > 4 * 3600:
        from .fetch import probe
        _remember_stream(probe(f"https://www.youtube.com/watch?v={video_id}"))
        hit = _streams.get(video_id)
    if not hit:
        raise RuntimeError("YouTube has no playable file for this video.")
    return hit[0], hit[1]


def caption_language() -> str:
    from .translate import target
    return target() or "source"


def caption_languages() -> list[dict]:
    from .translate import LANGUAGES
    return [{"id": "source", "label": "Same as spoken"}] + [{"id": k, "label": v} for k, v in LANGUAGES.items()]


def clip_layouts() -> list[dict]:
    from .captions import LAYOUTS
    return [{"id": k, "label": v[0], "w": v[1], "h": v[2]} for k, v in LAYOUTS.items()]


def asr_engine() -> str:
    from .asr import engine
    return engine()


def asr_engines() -> list[dict]:
    from .asr import ENGINES
    return [{"id": k, "label": v["label"], "languages": v["languages"], "codes": v["codes"]}
            for k, v in ENGINES.items()]


def video_info(url: str) -> dict:
    """Title, length and 'Most replayed' peaks, for the form (no download)."""
    from .fetch import _hms, peak_sections, probe

    info = probe(url)  # RuntimeError with YouTube's reason in plain words
    _remember_stream(info)
    duration = float(info.get("duration") or 0)
    heat = info.get("heatmap") or []
    # the same sections --peaks N downloads (N up to 10), hottest first
    peaks = peak_sections(heat, 10, float(env("PEAK_PAD_SECONDS", "30")), duration) if heat else []
    return {
        "id": info.get("id"),
        "title": info.get("title"),
        "channel": info.get("channel") or info.get("uploader"),
        "duration": duration,
        "duration_text": _hms(duration),
        "has_peaks": bool(heat),
        "language": (info.get("language") or "").split("-")[0].lower(),  # YouTube's audio language
        # YouTube won't play age-restricted (or embed-blocked) videos in its embedded
        # player: the page plays them through /api/stream instead
        "own_player": (int(info.get("age_limit") or 0) >= 18 or info.get("playable_in_embed") is False)
                      and bool(_streams.get(info.get("id") or "")),
        "earlier": earlier_clips(info.get("id") or ""),
        "peaks": [{"start": p["start"], "end": p["end"], "text": f"{_hms(p['start'])}-{_hms(p['end'])}",
                   "score": round(p["value"], 2), **_moment(heat, p["peak"], duration, p)} for p in peaks],
    }


def peak_width(heat: list[dict], peak: float) -> tuple[float, float]:
    """(left, right) where the replay curve around `peak` is above half the
    peak's height, interpolated between bin centres. YouTube always gives 100
    bins, so this is precise on short videos (a 10-min video has 6 s bins) and
    coarse on long streams (a 4 h stream has 2.4 min bins)."""
    bins = sorted(heat, key=lambda b: b["start_time"])
    mid = [(b["start_time"] + b["end_time"]) / 2 for b in bins]
    val = [float(b["value"]) for b in bins]
    k = next((i for i, b in enumerate(bins) if b["start_time"] <= peak <= b["end_time"]),
             min(range(len(bins)), key=lambda i: abs(mid[i] - peak)))
    half = val[k] / 2

    def cross(step: int) -> float:
        i = k
        while 0 <= i + step < len(bins) and val[i + step] > half:
            i += step
        j = i + step
        if not 0 <= j < len(bins):  # still hot at the edge of the video
            return bins[i]["start_time"] if step < 0 else bins[i]["end_time"]
        t = (val[i] - half) / (val[i] - val[j]) if val[i] != val[j] else 0.5
        return mid[i] + t * (mid[j] - mid[i])

    return cross(-1), cross(1)


def _moment(heat: list[dict], peak: float, duration: float, section: dict) -> dict:
    """What Pick times adds for a moment.

    Sharp peak (short videos): an exact window as wide as the peak (half-height
    width), MOMENT_MIN_SECONDS (15) to MOMENT_SECONDS (60), centred on it.
    Peak wider than that (long streams, where each heatmap bin is minutes long):
    the whole replayed section with ai=True, so the AI picks the best
    sentence-bounded clip nearest the peak, like Most replayed does."""
    shortest = float(env("MOMENT_MIN_SECONDS", "15"))
    longest = float(env("MOMENT_SECONDS", "60"))
    left, right = peak_width(heat, peak)
    centre = (left + right) / 2
    if right - left > longest:
        return {"peak": round(peak, 1), "peak_width": round(right - left), "ai": True,
                "clip_start": round(section["start"]), "clip_end": round(section["end"])}
    length = min(longest, max(shortest, right - left))
    start = max(0.0, centre - length / 2)
    end = start + length
    if duration and end > duration:
        end, start = duration, max(0.0, duration - length)
    return {"peak": round(centre, 1), "peak_width": round(right - left), "ai": False,
            "clip_start": round(start), "clip_end": round(end)}


def open_folder(path: Path) -> None:
    if sys.platform == "win32":
        os.startfile(path)  # noqa: S606
    else:
        subprocess.run(["open" if sys.platform == "darwin" else "xdg-open", str(path)])


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:  # keep the terminal quiet
        pass

    def _json(self, data: dict, code: int = 200) -> None:
        body = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}")

    def _bot_request(self, write: bool = False) -> bool:
        """Keep token-handling APIs local and reject cross-origin form requests."""
        port = self.server.server_port
        allowed = {f"127.0.0.1:{port}", f"localhost:{port}"}
        if self.headers.get("Host", "").lower() not in allowed:
            self._json({"error": "Open Clipping Studio on localhost."}, 403)
            return False
        if write:
            origin = self.headers.get("Origin", "").lower()
            if origin and origin not in {"http://" + host for host in allowed}:
                self._json({"error": "This request must come from Clipping Studio."}, 403)
                return False
            if self.headers.get_content_type() != "application/json":
                self._json({"error": "Expected JSON."}, 415)
                return False
            if not 0 < int(self.headers.get("Content-Length") or 0) <= 8192:
                self._json({"error": "Invalid bot setup request size."}, 413)
                return False
        return True

    def do_GET(self) -> None:
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if u.path == "/":
            body = PAGE.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif u.path == "/api/config":
            from .captions import TITLE_BACKGROUNDS, TITLE_DESIGNS, TITLE_FONTS
            from .translate import translation_model
            self._json({"server_version": SERVER_VERSION, "auto_telegram": False,
                        "caption_speakers": env("CAPTION_SPEAKERS", "streamer") if env("CAPTIONS", "1") == "1"
                                            else "none",
                        "ai_titles": env("CLIP_TITLES", "") == "ollama",
                        "engine": asr_engine(), "engines": asr_engines(),
                        "caption_lang": caption_language(), "caption_langs": caption_languages(),
                        "translate_model": translation_model(),
                        "translate_model_override": env("TRANSLATE_MODEL") or "",
                        "layout": env("LAYOUT", "split"), "layouts": clip_layouts(),
                        "transcribe_lang": env("TRANSCRIBE_LANG") or "", "game_lang": env("GAME_LANG") or "",
                        "title_font": env("TITLE_FONT", "impact"),
                        "title_background": env("TITLE_BACKGROUND", "dark"),
                        "title_design": env("TITLE_DESIGN", "headline"),
                        "title_designs": [{"id": k, "label": v} for k, v in TITLE_DESIGNS.items()],
                        "title_fonts": [{"id": k, "label": v[0], "family": v[1], "bold": v[2]}
                                        for k, v in TITLE_FONTS.items()],
                        "title_backgrounds": [{"id": k, "label": v[0], "pill": v[1], "text": v[2],
                                               "alpha": v[3]} for k, v in TITLE_BACKGROUNDS.items()]})
        elif u.path == "/api/post-preview":
            try:
                sets = [s for s in (q.get("sets", [""])[0]).split(";") if s]
                cap = q["caption"][0] if "caption" in q else None
                self._json(post_preview(q["clip_id"][0], sets, cap))
            except Exception as e:  # noqa: BLE001
                self._json({"error": f"{e!s:.300}"}, 400)
        elif u.path == "/api/publish-info":
            try:
                from .posting_calendar import load_calendar

                tg = q.get("destination") == ["telegram"]
                chans = {"configured": False, "channels": []} if tg else postiz_channels()
                if not JOB.running:  # joined videos made before they got a clips.csv row
                    try:
                        from .combine import register_joined_files
                        register_joined_files()
                    except Exception:  # noqa: BLE001  csv open in Excel: next time
                        pass
                synced = sync_postiz() if chans.get("configured") and not chans.get("error") else {}
                self._json({**chans, **synced, "accounts": load_accounts(), "social_accounts": load_social_accounts(), "clips": library_clips(),
                            "telegram_ready": telegram_ready(), "posting_calendar": load_calendar()})
            except Exception as e:  # noqa: BLE001
                self._json({"error": f"{e!s:.300}"}, 400)
        elif u.path == "/api/telegram-bots":
            if not self._bot_request():
                return
            try:
                from .telegram_bots import list_bots
                from .export import read_sheet
                streamers = sorted({row.get("channel", "").strip() for row in read_sheet(library_root() / "clips.csv")
                                    if row.get("channel", "").strip()})
                self._json({"bots": list_bots(), "streamers": streamers})
            except (OSError, ValueError, RuntimeError) as e:
                self._json({"error": str(e)[:200]}, 400)
        elif u.path == "/api/status":
            self._json(JOB.status(int(q.get("since", ["0"])[0])))
        elif u.path == "/api/info":
            try:
                self._json(video_info(q["url"][0]))
            except Exception as e:  # noqa: BLE001
                self._json({"error": f"{e!s:.300}"}, 400)
        elif u.path == "/api/voices/people":
            from .voices import load_people, public
            self._json({"people": public(load_people())})
        elif u.path == "/api/voices/samples":
            from .voices import load_people, sample_details
            pid = q.get("id", [""])[0]
            person = next((p for p in load_people() if p["id"] == pid), None) if re.fullmatch(r"p[0-9]+", pid) else None
            self._json({"id": pid, "samples": sample_details(person)}, 200) if person else self.send_error(404)
        elif u.path == "/api/voices/sample-audio":
            self._voices_sample_audio(q.get("id", [""])[0], q.get("n", [""])[0])
        elif u.path == "/api/voices/add/status":
            from .voice_add import status
            self._json(status(q.get("id", [""])[0]))
        elif u.path == "/api/voices/add/audio":
            from .voice_add import preview_audio
            try:
                path = preview_audio(q.get("token", [""])[0], q.get("id", [""])[0])
                body = path.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "audio/mp4")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
            except ValueError as e:
                self._json({"error": str(e)}, 404)
        elif u.path == "/api/voices/avatar":
            self._voices_avatar(q.get("id", [""])[0])
        elif u.path == "/api/voices/clip":
            self._voices_clip(q.get("file", [""])[0])
        elif u.path.startswith("/media/"):
            self._media(unquote(u.path.removeprefix("/media/")))
        elif u.path == "/api/stream":
            self._stream(q.get("id", [""])[0])
        elif u.path == "/api/stream-error":
            vid = q.get("id", [""])[0]
            self._json({"error": _stream_errors.get(vid, "")})
        elif u.path == "/api/discover/settings":
            from .discover import load_settings
            from collections import Counter
            counts = Counter(c.get("channel") for c in library_clips() if c.get("channel"))
            names = [n for n, _ in counts.most_common()]  # the streamer you clip most first
            self._json({**load_settings(), "library_streamers": names})
        elif u.path == "/api/edits":  # saved edits, newest first (without their contents)
            self._json({"edits": [{k: e.get(k) for k in ("id", "name", "auto", "saved")} |
                                  {"url": (e.get("edit") or {}).get("url", ""),
                                   "ranges": len((e.get("edit") or {}).get("ranges") or []),
                                   "video": (e.get("edit") or {}).get("video", ""),
                                   "sig": edit_signature(e.get("edit"))}
                                  for e in load_edits()]})
        elif u.path == "/api/edits/get":
            e = next((e for e in load_edits() if e.get("id") == q.get("id", [""])[0]), None)
            self._json(e or {"error": "That saved edit is gone."}, 200 if e else 404)
        elif u.path == "/api/stats":  # what's saved; no Postiz calls
            from .stats import best_hours, summary
            s = summary()
            hours, basis = best_hours(s)
            self._json({**s, "best_hours": hours, "best_basis": basis})
        elif u.path == "/api/analytics/links":
            from .channel_analytics import load_links
            self._json({"links": list(load_links().values())})
        elif u.path == "/api/best-times":  # the slots "Scheduled at the best times" would use
            from .stats import best_hours, next_slots, scheduled_times
            raw = q.get("n", ["1"])[0]
            n = max(1, min(50, int(raw) if raw.isdigit() else 1))
            hours, basis = best_hours()
            self._json({"slots": [t.isoformat() for t in next_slots(n, hours, scheduled_times())],
                        "hours": hours, "basis": basis})
        elif u.path == "/api/discover/embeddable":  # YouTube's player, or the app's own?
            vid = q.get("id", [""])[0]
            try:
                from .discover import embeddable
                ok = embeddable(vid) if re.fullmatch(r"[\w-]{11}", vid) else True
            except Exception:  # noqa: BLE001  can't tell: try YouTube's player
                ok = True
            self._json({"embeddable": ok})
        elif u.path == "/api/discover/results":
            ids = [x for x in (q.get("ids", [""])[0]).split(",") if x]
            self._json(FINDER.results(ids[:300]))
        elif u.path == "/api/moments/status":
            from .moments import SCORER
            vid = q.get("id", [""])[0]
            if not re.fullmatch(r"[\w-]{6,20}", vid):
                return self._json({"error": "Bad video id"}, 400)
            self._json(SCORER.status(vid))
        elif u.path == "/api/chat/status":
            from .chat import CHAT
            vid = q.get("id", [""])[0]
            if not re.fullmatch(r"[\w-]{6,20}", vid):
                return self._json({"error": "Bad video id"}, 400)
            self._json(CHAT.status(vid))
        elif u.path == "/api/comments/status":
            from .comments import COMMENTS
            vid = q.get("id", [""])[0]
            if not re.fullmatch(r"[\w-]{6,20}", vid):
                return self._json({"error": "Bad video id"}, 400)
            self._json(COMMENTS.status(vid))
        elif u.path == "/api/cover/img":
            self._cover_img(q.get("clip_id", [""])[0], q.get("k", [""])[0])
        else:
            self.send_error(404)

    def do_POST(self) -> None:
        u = urlparse(self.path)
        if u.path == "/api/start":
            self._start(self._body())
        elif u.path == "/api/cancel":
            JOB.cancel()
            self._json({"ok": True})
        elif u.path == "/api/video-game":
            req = self._body()
            vid = str(req.get("video_id", ""))
            if not re.fullmatch(r"[\w-]{6,20}", vid):
                return self._json({"error": "Bad video id"}, 400)
            try:
                self._json({"details": set_video_game(vid, str(req.get("game", "")), str(req.get("short", "")),
                                                      str(req.get("hashtag", "")))})
            except Exception as e:  # noqa: BLE001
                self._json({"error": f"{e!s:.300}"}, 400)
        elif u.path == "/api/accounts":
            try:
                save_accounts(self._body().get("accounts") or {})
                self._json({"ok": True, "accounts": load_accounts()})
            except Exception as e:  # noqa: BLE001
                self._json({"error": f"{e!s:.300}"}, 400)
        elif u.path == "/api/social-accounts":
            try:
                save_social_accounts(self._body().get("accounts"))
                self._json({"ok": True, "accounts": load_social_accounts()})
            except (ValueError, OSError) as e:
                self._json({"error": str(e)[:200]}, 400)
        elif u.path == "/api/clips":
            try:
                update_clips(self._body().get("updates") or [])
                self._json({"ok": True})
            except (Exception, SystemExit) as e:  # SystemExit: clips.csv is open in Excel
                self._json({"error": f"{e!s:.300}"}, 400)
        elif u.path == "/api/publish":
            self._publish(self._body())
        elif u.path == "/api/telegram":
            if self.headers.get_content_type() != "application/json":
                return self._json({"error": "Expected a JSON delivery plan."}, 415)
            try:
                self._telegram(self._body())
            except (ValueError, TypeError, KeyError, OSError) as e:
                self._json({"error": str(e)}, 400)
        elif u.path.startswith("/api/telegram-bots/"):
            if not self._bot_request(write=True):
                return
            try:
                from .telegram_bots import find_chats, register, unregister
                b = self._body()
                if u.path == "/api/telegram-bots/find":
                    self._json(find_chats(str(b.get("token", ""))))
                elif u.path == "/api/telegram-bots/register":
                    self._json({"bot": register(str(b.get("streamer", "")), str(b.get("token", "")),
                                                str(b.get("chat_id", "")), str(b.get("account_label", "")))})
                elif u.path == "/api/telegram-bots/delete":
                    unregister(str(b.get("streamer", "")))
                    self._json({"ok": True})
                else:
                    self.send_error(404)
            except (OSError, ValueError, RuntimeError) as e:
                self._json({"error": str(e)[:200]}, 400)
        elif u.path == "/api/join":
            self._join(self._body())
        elif u.path == "/api/edits/save":
            try:
                b = self._body()
                item = save_edit(b.get("name") or "", b.get("edit"), bool(b.get("auto")))
                self._json({"ok": True, "id": item["id"]})
            except (ValueError, OSError) as e:
                self._json({"error": str(e)[:200]}, 400)
        elif u.path == "/api/edits/rename":
            try:
                b = self._body()
                item = rename_edit(str(b.get("id") or ""), str(b.get("name") or ""))
                self._json({"ok": True, "id": item["id"], "name": item["name"]})
            except (ValueError, OSError) as e:
                self._json({"error": str(e)[:200]}, 400)
        elif u.path == "/api/edits/delete":
            b = self._body()
            try:
                n = delete_edits(b["ids"] if "ids" in b else [str(b.get("id") or "")])
                self._json({"ok": True, "deleted": n})
            except (ValueError, OSError) as e:
                self._json({"error": str(e)[:200]}, 400)
        elif u.path == "/api/analytics/link":
            from .channel_analytics import link
            try:
                b = self._body()
                self._json({"link": link(str(b.get("clip_id", "")), str(b.get("platform", "")), str(b.get("url", "")), str(b.get("posted_at", "")))})
            except (ValueError, RuntimeError, OSError) as e:
                self._json({"error": str(e)[:200]}, 400)
        elif u.path == "/api/stats/refresh":
            from .stats import best_hours, summary
            try:
                if env("YOUTUBE_API_KEY"):
                    from .channel_analytics import refresh_youtube
                    r = refresh_youtube()
                else:
                    from .stats import refresh
                    r = refresh()
            except (Exception, SystemExit) as e:  # noqa: BLE001  Postiz down / not set up
                return self._json({"error": f"Couldn't update stats: {str(e)[:200]}"}, 400)
            s = summary()
            hours, basis = best_hours(s)
            self._json({**s, **r, "best_hours": hours, "best_basis": basis})
        elif u.path.startswith("/api/discover/"):
            try:
                self._json(self._discover(u.path.removeprefix("/api/discover/"), self._body()))
            except Exception as e:  # noqa: BLE001  YouTube refused, network
                self._json({"error": f"{e!s:.300}"}, 400)
        elif u.path == "/api/suggest-titles":
            req = self._body()
            try:
                from .titles import suggest_titles
                self._json({"results": suggest_titles(req.get("url", ""), req.get("ranges") or [])})
            except Exception as e:  # bad URL, no captions, yt-dlp error
                self._json({"error": f"{e!s:.300}"}, 400)
        elif u.path == "/api/open-folder":
            root = library_root()
            root.mkdir(parents=True, exist_ok=True)
            open_folder(root)
            self._json({"ok": True})
        elif u.path in ("/api/voices/people", "/api/voices/assign", "/api/voices/sample",
                        "/api/voices/samples/remove"):
            try:
                self._voices_post("remove" if u.path.endswith("/samples/remove") else u.path.rsplit("/", 1)[1], self._body())
            except (ValueError, RuntimeError, subprocess.CalledProcessError) as e:
                self._json({"error": f"{e!s:.300}"}, 400)
        elif u.path in ("/api/voices/add/preview", "/api/voices/add/confirm", "/api/voices/add/more"):
            from . import voice_add
            try:
                req = self._body()
                pid = str(req.get("id") or "")
                if u.path.endswith("/confirm"):
                    self._json(voice_add.add(str(req.get("token") or ""), pid))
                elif u.path.endswith("/more"):
                    self._json(voice_add.start(pid, "more"))
                else:
                    self._json(voice_add.start(pid, "preview", url=str(req.get("url") or ""),
                                                start=req.get("start"), seconds=req.get("seconds"),
                                                use_main=bool(req.get("use_main"))))
            except (ValueError, RuntimeError) as e:
                self._json({"error": str(e)}, 400)
        elif u.path == "/api/retry":
            try:
                JOB.retry()
                self._json({"ok": True})
            except ValueError as e:
                self._json({"error": str(e)}, 409)
        elif u.path == "/api/chat/start":
            from .chat import CHAT
            url = str(self._body().get("url") or "").strip()
            if not re.match(r"https?://", url):
                return self._json({"error": "Load a YouTube link first."}, 400)
            try:
                self._json({"id": CHAT.start(url)})
            except (RuntimeError, ValueError) as e:
                self._json({"error": f"{e!s:.300}"}, 400)
        elif u.path == "/api/comments/start":
            from .comments import COMMENTS
            url = str(self._body().get("url") or "").strip()
            if not re.match(r"https?://", url):
                return self._json({"error": "Load a YouTube link first."}, 400)
            try:
                self._json({"id": COMMENTS.start(url)})
            except (RuntimeError, ValueError) as e:
                self._json({"error": f"{e!s:.300}"}, 400)
        elif u.path.startswith("/api/moments/"):
            self._moments(u.path.removeprefix("/api/moments/"), self._body())
        elif u.path.startswith("/api/calendar/"):
            self._calendar(u.path.removeprefix("/api/calendar/"), self._body())
        elif u.path.startswith("/api/cover/"):
            self._cover(u.path.removeprefix("/api/cover/"), self._body())
        else:
            self.send_error(404)

    def _voices_library_file(self, rel: str) -> Path:
        root = library_root().resolve()
        path = (root / unquote(rel)).resolve()
        if root not in path.parents or path.suffix.lower() != ".mp4":
            raise ValueError("Not a clip in your Clipping folder.")
        return path

    def _voices_clip(self, rel: str) -> None:
        """Who's speaking in a clip made with a color per voice (404 for other clips)."""
        from .voices import clip_info, find_clip
        try:
            final = find_clip(self._voices_library_file(rel))
        except ValueError as e:
            return self._json({"error": str(e)}, 400)
        if final is None:
            return self._json({"error": "This clip wasn't made with a color per voice."}, 404)
        self._json(clip_info(final))

    def _voices_avatar(self, pid: str) -> None:
        from .voices import avatar_file, load_people
        person = next((p for p in load_people() if p["id"] == pid), None)
        path = avatar_file(person) if person else None
        if not path:
            return self.send_error(404)
        body = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "image/png")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(body)

    def _voices_sample_audio(self, pid: str, number: str) -> None:
        from .voices import load_people, sample_audio_file
        if not re.fullmatch(r"p[0-9]+", pid) or not re.fullmatch(r"[0-9]+", number):
            return self.send_error(404)
        person = next((p for p in load_people() if p["id"] == pid), None)
        path = sample_audio_file(person, int(number)) if person else None
        if not path:
            return self.send_error(404)
        body = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "audio/mp4")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(body)

    def _voices_post(self, action: str, req: dict) -> None:
        from . import voices
        if action == "remove":
            pid, n = str(req.get("id") or ""), req.get("n")
            people = voices.load_people()
            person = next((p for p in people if p["id"] == pid), None) if re.fullmatch(r"p[0-9]+", pid) else None
            if not person or type(n) is not int:
                raise ValueError("Unknown voice sample.")
            voices.remove_sample(person, n)
            voices.save_people(people)
            return self._json({"people": voices.public(people), "samples": voices.sample_details(person)})
        if action == "sample":  # learn a streamer's voice from their videos (takes a minute or two)
            handle = str(req.get("handle") or "").strip()
            m = re.fullmatch(r"(?:https?://(?:www\.)?youtube\.com/)?@?([A-Za-z0-9][A-Za-z0-9._-]{2,29})/?", handle)
            if not m:
                raise ValueError("Type a YouTube handle, like @SakuraMiko.")
            from .enroll import sample
            person = sample(f"@{m.group(1)}", force=bool(req.get("again")))
            people = voices.load_people()
            if not person or not person.get("sampled_from"):
                why = voices.load_library()["skipped"].get(f"@{m.group(1)}".lower(), {}).get("why")
                raise ValueError(f"Couldn't learn @{m.group(1)}'s voice: {why or 'no clear voice found'}.")
            return self._json({"people": voices.public(people), "person": person["id"]})
        if action == "people":  # rename, recolor or delete saved people
            edits = {str(p.get("id")): p for p in req.get("people") or [] if isinstance(p, dict)}
            people = []
            for person in voices.load_people():
                if person["id"] not in edits:
                    continue  # deleted
                e = edits[person["id"]]
                name = " ".join(str(e.get("name") or person["name"]).split())[:40]
                color = str(e.get("color") or person["color"])
                if not re.fullmatch(r"#[0-9A-Fa-f]{6}", color):
                    raise ValueError("Colors are like #FF8800.")
                people.append({**person, "name": name or person["name"], "color": color.upper()})
            gone = {p["id"] for p in voices.load_people()} - {p["id"] for p in people}
            for pid in gone:
                (voices.voices_dir() / "avatars" / f"{pid}.png").unlink(missing_ok=True)
                voices.forget_samples({"id": pid})
            voices.save_people(people)
            return self._json({"people": voices.public(people)})
        # assign: this voice in this clip is <person> / a new person / hidden / automatic
        path = self._voices_library_file(str(req.get("file") or ""))
        final = voices.find_clip(path)
        if final is None:
            raise ValueError("This clip wasn't made with a color per voice.")
        to = req.get("to")
        if isinstance(to, dict):
            color = str(to.get("color") or "")
            to = {"name": str(to.get("name") or "")[:40],
                  "color": color.upper() if re.fullmatch(r"#[0-9A-Fa-f]{6}", color) else None}
        elif not isinstance(to, str):
            raise ValueError("Choose who this voice is.")
        info = voices.assign(final, str(req.get("key") or ""), to)
        shutil.copy2(final, path)  # the library copy gets the new captions
        self._json(info)

    def _moments(self, action: str, req: dict) -> None:
        """Score moments from captions (background), stop that, or check clip edges."""
        from .moments import SCORER, edges
        url = str(req.get("url") or "").strip()
        try:
            if action == "stop":
                SCORER.cancel()
                return self._json({"ok": True})
            if not re.match(r"https?://", url):
                return self._json({"error": "Load a YouTube link first."}, 400)
            if action == "score":
                self._json({"id": SCORER.start(url, bool(req.get("refresh")))})
            elif action == "edges":
                ranges = [r for r in req.get("ranges") or [] if isinstance(r, dict)][:60]
                self._json({"results": edges(url, ranges)})
            else:
                self.send_error(404)
        except (RuntimeError, ValueError) as e:
            self._json({"error": f"{e!s:.300}"}, 400)

    def _calendar(self, action: str, req: dict) -> None:
        """Move or remove a sent reminder (one platform of it), then tell its bot."""
        from .posting_calendar import move_target, remove_target
        from .telegram_delivery import notify_change
        clip_id, platform = str(req.get("clip_id") or ""), str(req.get("platform") or "")
        account = str(req.get("account") or "")
        if platform not in ("", "youtube", "tiktok"):
            return self._json({"error": "Unknown platform."}, 400)
        try:
            if action == "move":
                when = str(req.get("when") or "")
                from datetime import datetime
                if datetime.fromisoformat(when).timestamp() <= time.time():
                    raise ValueError("Pick a time that's still ahead.")
                entry, old = move_target(clip_id, platform, account, when)
                new = when
            elif action == "remove":
                entry, old = remove_target(clip_id, platform, account)
                new = None
            else:
                return self.send_error(404)
        except (ValueError, OSError) as e:
            return self._json({"error": str(e)[:200]}, 400)
        target = next((t for t in entry.get("targets", []) if t.get("platform") == platform
                       and t.get("account", "") == account), {"platform": platform, "account": account})
        notified, why = False, ""
        if req.get("notify", True):
            try:
                notified = notify_change(target, entry.get("title") or "Clip", old, new)
                why = "" if notified else "No saved Telegram bot sends this account's clips."
            except (ValueError, OSError) as e:  # saved; only the message failed
                why = str(e)[:200]
        from .posting_calendar import load_calendar
        self._json({"ok": True, "notified": notified, "notify_error": why, "posting_calendar": load_calendar()})

    def _clip_row(self, clip_id: str) -> tuple[dict, Path]:
        from .export import read_sheet
        root = library_root().resolve()
        row = next((r for r in read_sheet(root / "clips.csv") if r.get("clip_id") == clip_id), None)
        if not row or not row.get("file"):
            raise ValueError("That clip isn't in your library.")
        path = (root / row["file"]).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            raise ValueError("That clip's video is no longer in your Clipping folder.")
        return row, path

    def _cover(self, action: str, req: dict) -> None:
        from . import covers
        clip_id = str(req.get("clip_id") or "")
        try:
            if action == "candidates":
                row, path = self._clip_row(clip_id)
                look = {k: str(req[k]) for k in ("title_font", "title_background", "title_design")
                        if isinstance(req.get(k), str)}
                title = " ".join(str(req.get("title") or row.get("caption") or "").split())[:120]
                found = covers.make_candidates(clip_id, path, title, look)
                self._json({"candidates": found, "chosen": covers.chosen(clip_id) is not None})
            elif action == "choose":
                self._clip_row(clip_id)
                covers.choose(clip_id, int(req.get("k", -1)))
                self._json({"ok": True})
            elif action == "clear":
                covers.clear(clip_id)
                self._json({"ok": True})
            else:
                self.send_error(404)
        except (ValueError, OSError, subprocess.SubprocessError, SystemExit) as e:
            self._json({"error": f"{e!s:.300}"}, 400)

    def _cover_img(self, clip_id: str, k: str) -> None:
        from . import covers
        path = covers.chosen(clip_id) if k == "chosen" else covers.candidate(clip_id, int(k)) if k.isdigit() else None
        if not path or not path.is_file():
            return self.send_error(404)
        body = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", "image/jpeg")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _telegram(self, req: dict) -> None:
        from datetime import datetime
        from tempfile import NamedTemporaryFile
        from .common import WORK
        if JOB.running:
            return self._json({"error": "A job is already running."}, 409)
        if not telegram_ready():
            raise ValueError("Set your bot token and private chat ID in .env and restart the app.")
        clips = req["clips"]
        if not isinstance(clips, list) or not 1 <= len(clips) <= 500:
            raise ValueError("Select between 1 and 500 clips.")
        if len({c["id"] for c in clips}) != len(clips):
            raise ValueError("Select each clip once.")
        for c in clips:
            if not isinstance(c["title"], str) or (c.get("when") and datetime.fromisoformat(c["when"]).tzinfo is None):
                raise ValueError("Each posting time needs a time zone.")
        if not isinstance(req["sets"], list) or not isinstance(req["account"], str):
            raise ValueError("Invalid delivery account.")
        from .telegram_bots import routes as saved_bot_routes
        profiles = load_accounts()
        selected = req["sets"]
        if not selected or len(selected) > 20 or any(not isinstance(n, str) for n in selected) or len(selected) != len(set(selected)):
            raise ValueError("Select at least one set profile.")
        routes = saved_bot_routes()
        social_ids = {row["id"] for row in load_social_accounts()}
        for name in selected:
            profile = profiles.get(name)
            if not profile:
                raise ValueError(f"Set profile {name} is no longer available.")
            bot = profile.get("telegram_bot", "").casefold()
            if not bot or bot not in routes or not all(routes[bot]):
                raise ValueError(f"Assign a saved Telegram bot to {name} before sending.")
            if not any(identifier in social_ids for identifier in profile.get("account_ids", [])):
                raise ValueError(f"Add a YouTube or TikTok account to {name} before sending.")
        if not isinstance(req.get("covers", False), bool) or not isinstance(req.get("title_look") or {}, dict):
            raise ValueError("Invalid cover settings.")
        from .captions import TITLE_BACKGROUNDS, TITLE_DESIGNS, TITLE_FONTS
        look, allowed = req.get("title_look") or {}, {"title_font": TITLE_FONTS, "title_background": TITLE_BACKGROUNDS,
                                                       "title_design": TITLE_DESIGNS}
        req["title_look"] = {k: look[k] for k, ok in allowed.items() if look.get(k) in ok}
        req["manual"] = True
        WORK.mkdir(exist_ok=True)
        with NamedTemporaryFile(mode="w", prefix="telegram-plan-", suffix=".json", dir=WORK, encoding="utf-8", delete=False) as f:
            json.dump(req, f)
        try:
            JOB.start([f.name], len(clips), "telegram", {}, module="pipeline.telegram_delivery")
        except Exception:
            Path(f.name).unlink(missing_ok=True)
            raise
        self._json({"ok": True})

    def _publish(self, req: dict) -> None:
        """Send the ticked clips to Postiz as drafts (or scheduled posts)."""
        if JOB.running:
            return self._json({"error": "A job is already running."}, 409)
        ids = [str(i) for i in req.get("clip_ids") or [] if re.fullmatch(r"[\w-]+@\d+(j\w+|-[a-z-]+)?", str(i))]
        if not ids:
            return self._json({"error": "Tick at least one clip."}, 400)
        mode = req.get("mode")
        if mode not in ("draft", "schedule", "best"):  # posting immediately stays a CLI-only choice
            return self._json({"error": "Choose drafts or scheduled."}, 400)
        try:
            every = min(168.0, max(0.25, float(req.get("every_hours") or 6)))
        except ValueError:
            every = 6.0
        at = []
        if mode == "best":  # scheduled at the best times: one slot per clip
            from .stats import best_hours, next_slots, scheduled_times
            hours, _ = best_hours()
            at = [t.isoformat() for t in next_slots(len(ids), hours, scheduled_times())]
            mode = "schedule"
        args = ["--sheet", "--mode", mode, "--every-hours", f"{every:g}", "--clip-ids", ",".join(ids)]
        if at:
            args += ["--at", ",".join(at)]
        JOB.start(args, len(ids), "publish", {}, module="pipeline.publish")
        self._json({"ok": True})

    def _join(self, req: dict) -> None:
        """Join clips already in the library into one video (its own job)."""
        from .combine import TRANSITIONS
        if JOB.running:
            return self._json({"error": "A job is already running."}, 409)
        ids = [str(i) for i in req.get("clip_ids") or [] if re.fullmatch(r"[\w-]+@\d+(j\w+|-[a-z-]+)?", str(i))]
        if len(ids) < 2:
            return self._json({"error": "Tick at least 2 clips to join."}, 400)
        args = ["--clip-ids", ",".join(ids)]
        if req.get("transition") in TRANSITIONS:
            args += ["--transition", req["transition"]]
        title = " ".join(str(req.get("title") or "").split())[:200]
        args += ["--title", title] if title else ["--no-title"]
        caption = " ".join(str(req.get("caption") or "").split())[:150]
        if caption:
            args += ["--caption", caption]
        if req.get("layout") == "horizontal":  # a 16:9 YouTube compilation with chapters
            args += ["--layout", "horizontal"]
        settings = {}
        try:
            secs = float(req.get("transition_seconds") or 0)
        except (TypeError, ValueError):
            secs = 0
        if 0.1 <= secs <= 2:
            settings["COMBINE_FADE_SECONDS"] = f"{secs:g}"
        from .captions import TITLE_BACKGROUNDS, TITLE_DESIGNS, TITLE_FONTS
        if req.get("title_font") in TITLE_FONTS:
            settings["TITLE_FONT"] = req["title_font"]
        if req.get("title_background") in TITLE_BACKGROUNDS:
            settings["TITLE_BACKGROUND"] = req["title_background"]
        if req.get("title_design") in TITLE_DESIGNS:
            settings["TITLE_DESIGN"] = req["title_design"]
        JOB.start(args, 1, "join", settings, module="pipeline.combine")
        self._json({"ok": True})

    def _start(self, req: dict) -> None:
        if JOB.running:
            return self._json({"error": "A job is already running."}, 409)
        url = (req.get("url") or "").strip()
        if not re.match(r"https?://", url):
            return self._json({"error": "Paste a full video URL (https://…)."}, 400)
        mode = req.get("mode")
        args = [url]
        try:
            if mode == "peaks":
                n = max(1, min(10, int(req.get("peaks") or 3)))
                args += ["--peaks", str(n)]
                sections = n
            elif mode == "ranges":
                spec = req.get("ranges") or ""
                sections = len(parse_ranges(spec))
                if not sections:
                    return self._json({"error": "Add at least one time range."}, 400)
                args += ["--ranges", spec]
            elif mode == "whole":
                args += ["--top", str(max(1, min(20, int(req.get("top") or 5)))), "--max", "1"]
                sections = 1
            else:
                return self._json({"error": f"Unknown mode {mode!r}"}, 400)
        except (ValueError, SystemExit) as e:
            return self._json({"error": str(e)}, 400)
        titles = [" ".join(str(t or "").split())[:120] for t in req.get("clip_titles") or []]
        if mode == "ranges" and any(titles):
            args += ["--clip-titles", json.dumps(titles[:sections], ensure_ascii=False)]
        # Pick times: one joined video per group of ranges marked Join A, B, ...
        groups = []
        for g in req.get("join_groups") or [] if mode == "ranges" else []:
            nums = [int(n) for n in (g.get("ranges") or []) if str(n).isdigit() and 1 <= int(n) <= sections]
            if len(set(nums)) >= 2:
                groups.append({"ranges": list(dict.fromkeys(nums)),
                               "title": " ".join(str(g.get("title") or "").split())[:200]})
        if req.get("combine") and groups:
            args += ["--combine", "--join-groups", json.dumps(groups[:26], ensure_ascii=False)]
            from .combine import TRANSITIONS
            if req.get("transition") in TRANSITIONS:
                args += ["--transition", req["transition"]]
        elif req.get("combine"):
            args.append("--combine")
            join =[int(n) for n in req.get("join") or [] if str(n).isdigit()]
            if mode == "ranges" and join and len(join) < sections:
                args += ["--join", ",".join(map(str, join))]
            from .combine import TRANSITIONS
            if req.get("transition") in TRANSITIONS:
                args += ["--transition", req["transition"]]
            if req.get("show_title") is False:
                args.append("--no-title")
            elif (req.get("title") or "").strip():
                args += ["--title", " ".join(req["title"].split())[:200]]
        settings = {}
        if req.get("speakers") in ("all", "streamer", "split", "voices", "colors"):
            settings["CAPTION_SPEAKERS"] = req["speakers"]
            settings["CAPTIONS"] = "1"
        elif req.get("speakers") == "none":  # no captions; titles are still shown
            settings["CAPTIONS"] = "0"
        try:
            secs = float(req.get("transition_seconds") or 0)
        except (TypeError, ValueError):
            secs = 0
        if req.get("combine") and 0.1 <= secs <= 2:
            settings["COMBINE_FADE_SECONDS"] = f"{secs:g}"
        from .captions import TITLE_BACKGROUNDS, TITLE_DESIGNS, TITLE_FONTS
        if req.get("title_font") in TITLE_FONTS:
            settings["TITLE_FONT"] = req["title_font"]
        if req.get("title_background") in TITLE_BACKGROUNDS:
            settings["TITLE_BACKGROUND"] = req["title_background"]
        if req.get("title_design") in TITLE_DESIGNS:
            settings["TITLE_DESIGN"] = req["title_design"]
        from .captions import LAYOUTS
        if req.get("layout") in LAYOUTS:
            if req["layout"] == "track" and not env("PYANNOTE_AUTH_TOKEN"):
                return self._json({"error": "Following the speaker's face needs PYANNOTE_AUTH_TOKEN in .env."}, 400)
            settings["LAYOUT"] = req["layout"]
        if str(req.get("people_count") or "") in {"2", "3", "4", "5", "6"}:
            settings["SPEAKERS_NUM"] = str(req["people_count"])  # how many people talk (speaker detection)
        from .translate import LANGUAGES
        # the language spoken in this video ("auto" = detect); the prompt and game
        # language from .env only apply to your usual language (see clip.spoken_language)
        if req.get("spoken_lang") == "auto" or req.get("spoken_lang") in LANGUAGES:
            settings["SPOKEN_LANG"] = req["spoken_lang"]
        if req.get("caption_lang") == "source" or req.get("caption_lang") in LANGUAGES:
            settings["CAPTION_LANG"] = req["caption_lang"]
        model = req.get("translate_model")
        if isinstance(model, str) and re.fullmatch(r"[A-Za-z0-9._:/-]{1,100}", model.strip()):
            settings["TRANSLATE_MODEL"] = model.strip()
        from .asr import ENGINES
        if req.get("engine") in ENGINES:
            settings["TRANSCRIBE_ENGINE"] = req["engine"]
        if isinstance(req.get("ai_titles"), bool):
            settings["CLIP_TITLES"] = "ollama" if req["ai_titles"] else "off"
        JOB.start(args, sections, mode, settings)
        self._json({"ok": True})

    def _discover(self, action: str, req: dict) -> dict:
        from . import discover as dc
        if action == "streamer":  # the streamer's channel, guessed from your clips
            return {"channel_url": dc.streamer_channel(str(req.get("name") or ""))}
        if action == "save":  # {name, channel_url, clippers: [{name, url, on}]}
            name = " ".join(str(req.get("name") or "").split())[:80]
            if not name:
                raise ValueError("Pick a streamer first.")
            data = dc.load_settings()
            channel_url = str(req.get("channel_url") or "").strip()[:300]
            if channel_url:
                channel_url = dc._channel_url(channel_url)
            data.setdefault("streamers", {})[name] = {
                "channel_url": channel_url,
                "clippers": [{"name": str(c.get("name") or "")[:80], "url": str(c.get("url") or "")[:300],
                              "on": bool(c.get("on", True))}
                             for c in req.get("clippers") or [] if c.get("url")][:60]}
            dc.save_settings(data)
            return {"ok": True}
        if action == "unregister":
            name = " ".join(str(req.get("name") or "").split())[:80]
            if not name:
                raise ValueError("Select a registered channel first.")
            data = dc.load_settings()
            streamers = data.get("streamers") or {}
            if name not in streamers:
                raise ValueError("That source channel is no longer registered.")
            del streamers[name]
            data["streamers"] = streamers
            dc.save_settings(data)
            return {"ok": True}
        if action == "clippers":  # search YouTube for channels clipping this streamer
            name = str(req.get("name") or "").strip()
            if not name:
                raise ValueError("Pick a streamer first.")
            mine = [c.get("name") or "" for c in postiz_channels().get("channels", [])]
            cid = ""
            if req.get("channel_url"):
                m = re.search(r"/channel/(UC[\w-]{22})", req["channel_url"])
                cid = m.group(1) if m else ""
            return {"clippers": dc.find_clippers(name, cid, mine)[:40]}
        if action == "channel":  # a channel you typed: its name and URL
            import yt_dlp
            url = dc._channel_url(str(req.get("url") or ""))
            info = {}
            for tab in ("shorts", "videos"):
                with yt_dlp.YoutubeDL(dc._flat_opts(1)) as y:
                    info = y.extract_info(f"{url}/{tab}", download=False) or {}
                if info.get("entries"):
                    break
            if not (info.get("channel") or info.get("uploader")):
                raise ValueError("No YouTube channel found at that address.")
            return {"name": info.get("channel") or info.get("uploader"),
                    "url": info.get("channel_url") or url}
        if action == "clips":  # the ticked clippers' Shorts and videos
            out = []
            for url in [str(u) for u in req.get("channels") or []][:20]:
                try:
                    out += dc.list_clips(url, int(req.get("per_tab") or 30))
                except Exception:  # noqa: BLE001  one bad channel doesn't stop the rest
                    continue
            return {"clips": out}
        if action == "search":  # clips matching words like "Windah GTA"
            q = " ".join(str(req.get("query") or "").split())[:100]
            if not q:
                raise ValueError("Type what to search for, e.g. Windah GTA.")
            m = re.search(r"/channel/(UC[\w-]{22})", str(req.get("channel_url") or ""))
            return {"clips": dc.search_clips(q, m.group(1) if m else "")}
        if action == "from-source":  # clips made from this video: start (or reuse) the scan
            m = re.search(r"(?:v=|youtu\.be/|live/|shorts/)([\w-]{11})", str(req.get("url") or ""))
            vid = m.group(1) if m else str(req.get("url") or "").strip()
            if not re.fullmatch(r"[\w-]{11}", vid):
                raise ValueError("Paste the link of a YouTube video or stream.")
            if SOURCE_SCAN.busy and SOURCE_SCAN.video_id != vid:
                raise ValueError("Still checking another video; try again when it's done.")
            urls = [str(u) for u in req.get("clippers") or []][:20]
            SOURCE_SCAN.start(vid, urls, bool(req.get("refresh")))
            return {"video_id": vid, **SOURCE_SCAN.status(vid)}
        if action == "from-source-status":
            return SOURCE_SCAN.status(str(req.get("video_id") or ""))
        if action == "from-tiktok":
            url = str(req.get("url") or "").strip()
            m = re.search(r"tiktok\.com/@[^/]+/video/(\d{15,22})", url, re.I)
            if not m:
                raise ValueError("Paste a public TikTok video link.")
            video_id = m.group(1)
            if TIKTOK_SCAN.busy and TIKTOK_SCAN.video_id != video_id:
                raise ValueError("Still checking another TikTok clip; try again when it's done.")
            TIKTOK_SCAN.start(video_id, url, str(req.get("streamer_url") or "").strip(),
                              bool(req.get("refresh")))
            return {"video_id": video_id, **TIKTOK_SCAN.status(video_id)}
        if action == "from-tiktok-status":
            return TIKTOK_SCAN.status(str(req.get("video_id") or ""))
        if action == "find":  # queue source lookups
            FINDER.add([str(x) for x in req.get("ids") or []][:200], str(req.get("streamer_url") or ""),
                       bool(req.get("refresh")))
            return FINDER.results([str(x) for x in req.get("ids") or []][:200])
        raise ValueError(f"Unknown action {action}")

    def _stream(self, video_id: str) -> None:
        """Pass a YouTube video through to the page's own player, with Range
        support for seeking (for videos YouTube won't play embedded)."""
        import requests
        if not re.fullmatch(r"[\w-]{11}", video_id or ""):
            return self.send_error(400)
        try:
            r = None
            for attempt in range(2):
                src, headers = stream_source(video_id)
                if self.headers.get("Range"):
                    headers = {**headers, "Range": self.headers["Range"]}
                r = requests.get(src, headers=headers, stream=True, timeout=30)
                if r.status_code != 403 or attempt:
                    break
                r.close()
                _streams.pop(video_id, None)  # signed YouTube URL expired early
            if r is None:
                raise RuntimeError("YouTube did not return a video stream.")
            if r.status_code not in (200, 206, 416):
                detail = f"YouTube returned HTTP {r.status_code} while opening the video."
                _stream_errors[video_id] = detail
                r.close()
                return self._json({"error": detail}, 502)
            _stream_errors.pop(video_id, None)
        except Exception as e:  # noqa: BLE001
            detail = str(e)[:300] or "Could not open the YouTube video stream."
            _stream_errors[video_id] = detail
            return self._json({"error": detail}, 502)
        self.send_response(r.status_code)
        for h in ("Content-Type", "Content-Length", "Content-Range", "Accept-Ranges"):
            if r.headers.get(h):
                self.send_header(h, r.headers[h])
        self.end_headers()
        try:
            for chunk in r.iter_content(1 << 16):
                self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass  # the player seeked away and dropped this request
        finally:
            r.close()

    def _media(self, rel: str) -> None:
        """Serve a finished clip from the library, with Range support for seeking."""
        root = library_root().resolve()
        path = (root / rel).resolve()
        if root not in path.parents or not path.is_file():
            return self.send_error(404)
        size = path.stat().st_size
        start, end = 0, size - 1
        m = re.match(r"bytes=(\d*)-(\d*)", self.headers.get("Range") or "")
        if m and (m.group(1) or m.group(2)):
            if m.group(1):
                start = int(m.group(1))
                end = int(m.group(2)) if m.group(2) else end
            else:  # suffix range: last N bytes
                start = max(0, size - int(m.group(2)))
            end = min(end, size - 1)
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        else:
            self.send_response(200)
        self.send_header("Content-Type", mimetypes.guess_type(path.name)[0] or "application/octet-stream")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        self.end_headers()
        with path.open("rb") as f:
            f.seek(start)
            left = end - start + 1
            try:
                while left > 0:
                    chunk = f.read(min(1 << 20, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass  # browser stopped reading (seeking / closed the tab)


def main() -> None:
    load_env()
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=int(env("APP_PORT", "8765")))
    ap.add_argument("--no-browser", action="store_true")
    a = ap.parse_args()
    server = ThreadingHTTPServer(("127.0.0.1", a.port), Handler)
    if env("TELEGRAM_BUTTONS", "1") == "1":
        from .telegram_buttons import POLLER
        POLLER.start()  # ✅ / ⏰ / ❌ taps under the clips the bots sent
    url = f"http://127.0.0.1:{a.port}"
    print(f"Clipping app running at {url}  (close this window or press Ctrl+C to stop)")
    if not a.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        JOB.cancel()


if __name__ == "__main__":
    main()
