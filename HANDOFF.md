# Shared project handoff

This file is the shared working memory for Codex and Claude Code. Read it before
starting project work, and update **Current work** and **Recent changes** before
handing the task to the other coding agent. Keep secrets out of this file.

## Project

Windows local YouTube clipping app in this repo. Main UI is `pipeline/app.html`;
the stdlib HTTP server and API are in `pipeline/app.py`; processing is in the
`pipeline/` Python modules. The app normally listens on `127.0.0.1:8765`. The
publish integration sends drafts to the user's self-hosted Postiz.

## User constraints and preferences

- Never commit `.env` or disclose secret values. The user enters and manages
  tokens and keys themselves.
- Never publish a real post to Postiz. Any publishing checks must use a fake or
  local test setup with an isolated temporary clips library.
- Prefer app-drawn controls over browser-native dropdowns and controls.
- The user often switches between Codex and Claude Code; keep this file current
  so either agent can resume without asking for a recap.

## Current work

- User reports that videos won't play in **Find Clips** (the UI said
  “Couldn't play this video here”).
- Updated `pipeline/app.py` so an expired YouTube media URL is refreshed once,
  failed upstream HTTP responses are returned as a clear JSON error, and the
  reason is available from `/api/stream-error?id=...`.
- Updated the Find Clips player in `pipeline/app.html` to show that proxy reason
  or, if unavailable, the browser's media error instead of only a generic line.
- Fixed a collapsed YouTube iframe host in `playMoment()` by giving the host
  element an explicit 100% width and height inside its 16:9 frame.
- The shell sandbox could not reach loopback, but the browser could open the
  user's live app at `http://127.0.0.1:8765/`. After loading Find Clips, played
  one matched moment in its source stream and the corresponding moment in the
  clipper video; both played successfully. Restored the app to the Clip a video
  tab afterward.
- The implementation and shared handoff notes were committed and pushed as
  `46bd9a8 Find Clips: fix playback and share handoff notes`.
- If the user still encounters a failure, get the affected YouTube video and
  the specific error shown in the player; the tested clips worked after the
  iframe size and proxy diagnostics fixes.

## Recent repository state

- Latest prior feature commit: `88a0f71 Publish: send clips in the order you ticked them`.
- At start of current task, `main` matched `origin/main` and had no local edits.
- Current task's implementation and shared instructions are in pushed commit
  `46bd9a8`; browser playback has been checked successfully on a source stream
  moment and a clipper video.
- Never assume a prior summary is newer than the actual working tree; check
  `git status` and recent history first.

## Relevant Find Clips playback design

- `playMoment()` in `pipeline/app.html` chooses YouTube's iframe player when
  `/api/discover/embeddable` says it is allowed, otherwise the app's own player.
- The app's own player reads `/api/stream?id=...`; `stream_source()` in
  `pipeline/app.py` selects/proxies a progressive YouTube format and supports
  byte ranges. Age-restricted videos depend on the user's local YouTube cookies.
- Do not print or inspect cookie contents. If authentication is expired, explain
  that through the app's existing friendly yt-dlp error text.

## Recent user-request context

The app already includes Find Clips (locate other clippers' videos and matching
source moments), edit drafts, individual and joined clips, title options,
performance stats, Postiz account sets and upload status, and clip publishing.
Recent requests also changed YouTube descriptions and TikTok captions, stripped
timestamps from source links in descriptions, and preserved the user's selected
order when sending clips to Postiz. Refer to Git history and the relevant code
for exact implementation details.
