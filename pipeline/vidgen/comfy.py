"""Run the local ComfyUI server and submit workflows over HTTP."""

import json
import mimetypes
import os
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from uuid import uuid4


COMFY_DIR = Path(os.environ.get("COMFYUI_DIR") or r"C:\Users\user\ComfyUI\ComfyUI_windows_portable")
COMFY_URL = (os.environ.get("COMFYUI_URL") or "http://127.0.0.1:8188").rstrip("/")
_PROCESS = None
_LOCK = threading.Lock()
_MEDIA = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tiff", ".gif",
          ".mp4", ".webm", ".mkv", ".mov", ".avi"}


def _open(route, body=None, headers=None, timeout=10):
    base = (os.environ.get("COMFYUI_URL") or COMFY_URL).rstrip("/")
    request = urllib.request.Request(base + route, data=body, headers=headers or {})
    try:
        return urllib.request.urlopen(request, timeout=timeout)
    except urllib.error.HTTPError as exc:
        with exc:
            detail = exc.read().decode("utf-8", "replace")
        try:
            payload = json.loads(detail)
        except ValueError:
            payload = {}
        error = payload.get("error", {}) if isinstance(payload, dict) else {}
        if isinstance(error, dict):
            message = ". ".join(str(error[key]) for key in ("message", "details") if error.get(key))
        else:
            message = str(error)
        nodes = payload.get("node_errors", {}) if isinstance(payload, dict) else {}
        node_messages = [
            f"{node.get('class_type', node_id)} ({node_id}): "
            + " ".join(str(problem[key]) for key in ("message", "details") if problem.get(key))
            for node_id, node in nodes.items() for problem in node.get("errors", [])
        ]
        message = "\n".join(filter(None, [message, *node_messages])) or detail
        raise RuntimeError(f"ComfyUI {route} (HTTP {exc.code}): {message}") from exc
    except (OSError, urllib.error.URLError) as exc:
        raise RuntimeError(f"Could not reach ComfyUI at {base}: {exc}") from exc


def _json(route, data=None, timeout=10):
    body = json.dumps(data).encode("utf-8") if data is not None else None
    with _open(route, body, {"Content-Type": "application/json"}, timeout=timeout) as response:
        raw = response.read()
    return json.loads(raw) if raw else {}


def running():
    """Return whether ComfyUI responds to its health endpoint."""
    try:
        return "system" in _json("/system_stats", timeout=2)
    except (RuntimeError, ValueError, OSError):
        return False


def _stop_owned():
    global _PROCESS
    if _PROCESS is not None:
        if _PROCESS.poll() is None:
            _PROCESS.terminate()
            _PROCESS.wait(timeout=10)
        _PROCESS = None


def ensure_running(log=print):
    """Start the portable server if needed, and wait until it accepts requests."""
    global _PROCESS
    with _LOCK:
        if running():
            return
        directory = Path(os.environ.get("COMFYUI_DIR") or COMFY_DIR).resolve()
        base = (os.environ.get("COMFYUI_URL") or COMFY_URL).rstrip("/")
        log_path = directory.parent / "comfyui.log"
        if _PROCESS is None or _PROCESS.poll() is not None:
            url = urllib.parse.urlsplit(base)
            if url.hostname not in ("localhost", "127.0.0.1") or url.scheme != "http":
                raise RuntimeError(f"ComfyUI is unavailable at {base}.")
            python = directory / "python_embeded" / "python.exe"
            main = directory / "ComfyUI" / "main.py"
            if not python.is_file() or not main.is_file():
                raise RuntimeError(f"Portable ComfyUI was not found at {directory}. Set COMFYUI_DIR.")
            log(f"[comfy] starting ComfyUI, logs at {log_path}")
            flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
            with log_path.open("ab") as output:
                _PROCESS = subprocess.Popen(
                    [str(python), "-s", str(main), "--listen", "127.0.0.1",
                     "--port", str(url.port or 80), "--disable-auto-launch"],
                    cwd=directory, stdin=subprocess.DEVNULL, stdout=output,
                    stderr=subprocess.STDOUT, creationflags=flags,
                )
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            code = _PROCESS.poll()
            if code is not None:
                _PROCESS = None
                raise RuntimeError(f"ComfyUI exited with code {code}. See {log_path}.")
            if running():
                log("[comfy] ready")
                return
            time.sleep(1)
        _stop_owned()
        raise RuntimeError(f"ComfyUI did not start within 120 seconds. See {log_path}.")


def stop():
    """Stop the ComfyUI process started by this client, if any."""
    with _LOCK:
        _stop_owned()


def upload_image(path):
    path = Path(path)
    boundary = uuid4().hex
    filename = f"{uuid4().hex}{path.suffix.lower()}"
    content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    preamble = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="image"; filename="{filename}"\r\n'
        f"Content-Type: {content_type}\r\n\r\n"
    )
    body = preamble.encode("ascii") + path.read_bytes() + f"\r\n--{boundary}--\r\n".encode("ascii")
    with _open("/upload/image", body, {"Content-Type": f"multipart/form-data; boundary={boundary}"}) as response:
        uploaded = json.load(response)
    return "/".join(filter(None, (uploaded.get("subfolder"), uploaded["name"])))


def _download(item, out_dir):
    filename = item["filename"].replace("\\", "/").rsplit("/", 1)[-1]
    dest = out_dir / filename
    if dest.exists():
        dest = dest.with_stem(f"{dest.stem}-{uuid4().hex[:8]}")
    query = urllib.parse.urlencode({
        "filename": item["filename"], "subfolder": item.get("subfolder", ""),
        "type": item.get("type", "output"),
    })
    pending = None
    try:
        with _open(f"/view?{query}", timeout=120) as response:
            with tempfile.NamedTemporaryFile(dir=out_dir, suffix=".tmp", delete=False) as handle:
                pending = Path(handle.name)
                shutil.copyfileobj(response, handle)
        pending.replace(dest)
    finally:
        if pending is not None:
            pending.unlink(missing_ok=True)
    return dest


def _outputs(history, out_dir):
    status = history.get("status", {})
    for kind, event in status.get("messages", []):
        if kind in ("execution_error", "execution_interrupted"):
            message = event.get("exception_message") or kind.replace("_", " ")
            node = event.get("node_type") or event.get("node_id")
            suffix = f" in {node}" if node else ""
            raise RuntimeError(f"ComfyUI{suffix}: {message}")
    if status.get("status_str") == "error":
        raise RuntimeError(f"ComfyUI workflow failed: {status}")
    descriptors = [
        item
        for node in history.get("outputs", {}).values()
        for items in node.values() if isinstance(items, list)
        for item in items if isinstance(item, dict) and "filename" in item
        and Path(item["filename"]).suffix.lower() in _MEDIA
    ]
    if not descriptors:
        raise RuntimeError("ComfyUI completed the workflow without any media outputs.")
    out_dir.mkdir(parents=True, exist_ok=True)
    return [_download(item, out_dir) for item in descriptors]


def run(graph, out_dir, timeout=1800, log=print):
    """Queue a workflow, wait for its history entry, and download its media."""
    prompt = _json("/prompt", {"prompt": graph, "client_id": uuid4().hex})
    prompt_id = prompt["prompt_id"]
    deadline = time.monotonic() + timeout
    log("[comfy] workflow queued")
    last_position = None
    while (remaining := deadline - time.monotonic()) > 0:
        history = _json(f"/history/{prompt_id}", timeout=min(10, remaining))
        if prompt_id in history:
            result = _outputs(history[prompt_id], Path(out_dir))
            log(f"[comfy] saved {len(result)} output(s)")
            return result
        if last_position != 0 and (remaining := deadline - time.monotonic()) > 0:
            queue = _json("/queue", timeout=min(10, remaining))
            if any(row[1] == prompt_id for row in queue.get("queue_running", [])):
                last_position = 0
                log("[comfy] workflow running")
            else:
                pending = sorted(queue.get("queue_pending", []), key=lambda row: row[0])
                position = next((i for i, row in enumerate(pending, 1) if row[1] == prompt_id), None)
                if position is not None and position != last_position:
                    last_position = position
                    log(f"[comfy] queue position {position}/{len(pending)}")
        time.sleep(max(0, min(1, deadline - time.monotonic())))
    raise RuntimeError(f"ComfyUI workflow {prompt_id} timed out after {timeout} seconds.")


def free_memory():
    """Ask an active ComfyUI server to unload its models and release memory."""
    if running():
        _json("/free", {"unload_models": True, "free_memory": True})
