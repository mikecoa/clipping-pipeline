"""Find where the streamer's facecam sits in a video (FACECAM_BOX=auto).

Streamers move and resize their camera between streams, so a fixed box crops
the wrong area. Faces are detected (OpenCV Haar cascade) in frames sampled
across the video; the facecam is the face found in the same spot in the most
frames (game characters move around, the camera overlay doesn't). The crop box
is built around that face, in the 1920x1080 coordinates FACECAM_BOX uses.
"""
from __future__ import annotations

from pathlib import Path

import numpy as np


def detect(video: Path, start: float | None = None, end: float | None = None,
           samples: int = 40) -> tuple[str | None, str]:
    """('x,y,w,h' or None, description), from frames between start and end
    seconds (default: the whole video). The camera can move within a stream
    (e.g. a bigger cam during the intro), so clips are checked on their own."""
    import cv2

    cap = cv2.VideoCapture(str(video))
    n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT)) or 0
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    if n <= 0:
        return None, "can't read the video"
    f0 = int(start * fps) if start is not None else 0
    f1 = min(n, int(end * fps)) if end is not None else n
    cascade = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    faces = []  # (cx, cy, w, h) in 1920x1080 coordinates
    used = 0
    for k in range(samples):
        cap.set(cv2.CAP_PROP_POS_FRAMES, f0 + int((f1 - f0) * (k + 0.5) / samples))
        ok, frame = cap.read()
        if not ok:
            continue
        used += 1
        # any source size -> 960x540, so detections x2 are in 1920x1080 coordinates
        gray = cv2.cvtColor(cv2.resize(frame, (960, 540)), cv2.COLOR_BGR2GRAY)
        for x, y, w, h in cascade.detectMultiScale(gray, 1.1, 6, minSize=(30, 30)):
            x, y, w, h = x * 2, y * 2, w * 2, h * 2
            faces.append((x + w / 2, y + h / 2, w, h))
    cap.release()
    if not faces:
        return None, f"no face found in {used} frames"

    # the facecam: the spot (within 8% of the frame) with faces in the most frames
    pts = np.array(faces)
    best, best_n = None, 0
    for cx, cy, _, _ in pts:
        near = pts[(abs(pts[:, 0] - cx) < 150) & (abs(pts[:, 1] - cy) < 90)]
        if len(near) > best_n:
            best, best_n = near, len(near)
    if best_n < max(3, used * 0.25):
        return None, f"no steady face (best spot in {best_n} of {used} frames)"
    cx, cy, fw, fh = np.median(best, axis=0)

    # camera box around the face: ~3x face width, from above the head to the chest
    w, h = 3.0 * fw, 2.6 * fh
    x, y = cx - w / 2, cy - 1.1 * fh
    x, y = max(0, min(x, 1920 - w)), max(0, min(y, 1080 - h))
    w, h = min(w, 1920 - x), min(h, 1080 - y)
    box = f"{int(x)},{int(y)},{int(w)},{int(h)}"
    return box, f"face in the same spot in {best_n} of {used} frames"
