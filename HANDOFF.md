# Shared project handoff

This file is the shared working memory for Codex and Claude Code. Read it before
starting project work, and update **Current work** and **Recent changes** before
handing the task to the other coding agent. Keep secrets out of this file.

## Project

Windows local YouTube clipping app in this repo. Main UI is `pipeline/app.html`;
the stdlib HTTP server and API are in `pipeline/app.py`; processing is in the
`pipeline/` modules. The app listens on `127.0.0.1:8765`. Publishing uses the
user's self-hosted Postiz.

## User constraints and preferences

- Never commit `.env` or disclose secret values. The user enters and manages
tokens and keys themselves.
- Never publish a real post to Postiz. Checks use a fake or local setup with an
isolated temporary clips library.
- Prefer app-drawn controls over browser-native dropdowns and controls.
- Keep this file current so Codex and Claude Code can resume without a recap.

## Current work

- The app at `http://127.0.0.1:8765/` had been served by an older system-Python
process, which rejected the TikTok action as `Unknown action from-tiktok`.
Verified it was idle, replaced it with this repo's `.venv` app process, and
confirmed the current API route responds. Reload the app page to load the fixed
UI.
- Find Clips accepts a TikTok clip URL and tries to find the original YouTube
moment. The user-approved example `7714506948875570439` downloaded and
transcribed; 24 Windah uploads were checked, but no transcript match was strong
enough to report. Never show unrelated candidates as verified matches.
- Recovered a Pick times edit for Windah's video `45r3OyaxvFE`, saved in
`Desktop\Clipping\edits.json` as `Recovered — GTA VI Gameplay #1 · 12 moments,
3 joined`. It has 12 ranges and groups A/B/C inferred from the 3 existing joined
MP4s, so the user can reopen and revise it.
- Pick times joined groups now omit their member clips from exported files;
ungrouped ranges still export individually. The progress summary counts the
joined outputs and standalone clips together.
- Title overlays have headline, pills, and plain designs; headline is the
current default. Find Clips playback buttons identify source and clipper.
- Current local changes are in `.env.example`, `pipeline/app.html`,
`pipeline/app.py`, `pipeline/captions.py`, `pipeline/discover.py`,
`pipeline/run.py`, and `HANDOFF.md`. `.env` is untouched.

## Recent repository state

- Previous playback work is in pushed commit `46bd9a8`; source and clipper
videos played in the browser after the iframe/proxy fixes.
- Latest local task changes are not committed yet. `.venv\Scripts\python.exe
-m compileall -q pipeline` and `git diff --check` passed. TikTok example has no
verified match yet.
- Check `git status` and history before editing. Never stage `.env`.

## Find Clips playback design

- `playMoment()` in `pipeline/app.html` chooses YouTube's iframe player when
`/api/discover/embeddable` allows it, otherwise the app's own player.
- The app player reads `/api/stream?id=...`; `stream_source()` in
`pipeline/app.py` selects/proxies a progressive YouTube format and supports
byte ranges. Age-restricted videos depend on the user's local YouTube cookies.
- Do not print or inspect cookie contents. If authentication is expired, explain
that through the app's existing friendly yt-dlp error text.

## Recent user-request context

The app includes Find Clips, saved edits, solo and joined clips, title options,
performance stats, Postiz account sets and upload status, and clip publishing.
Recent changes updated descriptions and TikTok captions, removed timestamps from
source links, preserved selected Postiz order, added Find Clips playback labels
and TikTok source lookup, and made selected joined Pick times ranges export as
joined videos only. See Git history and relevant code for details.