# Shared project handoff

This file is the shared working memory for Codex and Claude Code. Read it before
starting project work, and update **Current work** and **Recent changes** before
handing the task to the other coding agent. Keep secrets out of this file.

## Project

Windows local YouTube clipping app in this repo. Main UI is `pipeline/app.html`;
the stdlib HTTP server and API are in `pipeline/app.py`; processing is in the
`pipeline/` modules. The app listens on `127.0.0.1:8765`. Current delivery
uses private Telegram bots and manual YouTube/TikTok uploads; legacy Postiz
code remains for existing data and statistics.

## User constraints and preferences

- Never commit `.env` or disclose secret values. The user enters and manages
tokens and keys themselves.
- Never publish a real post to Postiz. Checks use a fake or local setup with an
isolated temporary clips library.
- Prefer app-drawn controls over browser-native dropdowns and controls.
- Keep this file current so Codex and Claude Code can resume without a recap.

## Current work

- **Saved edits clean-up (2026-12-11):** an automatic "Used for clips" save now
  replaces that video's previous auto entry (one per video; named saves stay).
  The Saved edits panel has Select (checkboxes, Select all, Delete selected),
  Delete duplicates (same video + ranges, newest kept) and Delete all "Used for
  clips", all through the app's confirm box. `POST /api/edits/delete` takes
  `{ids: [...]}` (or the old `{id}`); `/api/edits` lists a `sig` per edit.
  Existing entries were left for the user to clean up. Tests:
  `tests/test_saved_edits.py`. Codex hit its usage limit on this task, so
  Claude did it. Review follow-up (uncommitted): select mode now exits when
  fewer than 2 edits remain (the toolbar with Done hides then), and the
  one-duplicate confirm reads "repeats". Browser-checked with TEMP entries only.
- **Add voice samples (2026-12-11):** The Samples dialog prepares a timed
  YouTube portion in a background job, selects the best matching speaker,
  plays the exact excerpt for confirmation, and appends it to the person's
  voice. Weak matches require an explicit main-voice override. A channel action
  samples two more unsampled videos. CLI has `--add` and `--more`; the library
  cap is 20, with user additions protected from automatic trimming. Committed
  in ddf8324 (`voice_add.py`, `voices.py`, `enroll.py`, `app.py`, `app.html`). A real API add to
  Suisei used `tOzGNGGu06w` at 10:00 for 45 seconds: preview match 0.82,
  saved profile match 0.90. Samples shows Play and the timestamped link.
  Dialog screenshot: `%USERPROFILE%/.t3/userdata/browser-artifacts/browser-screenshot-localhost-mxiw8ixo-291c2387.png`.

- **Japanese → English captions and timing (2026-12-11):** Translation now rejects
  empty, wrong-count, and CJK-in-English responses/cache entries; retries failed
  batches in smaller pieces and individual lines. If Japanese cannot be translated,
  clipping errors explicitly instead of burning the wrong language. Captions have
  a default 0.15 s presentation lead (`CAPTION_LEAD`); detected speech turns snap
  late ASR utterance starts to the audio onset. Whisper retries long VAD speech
  gaps in 7 s windows. A recent 51 s Japanese source had no transcript words
  until 17.67 s even though speech began at 0.03 s; the recovered transcript
  starts at 0.19 s. A scratch English rerender with the recovered transcript is
  at `%TEMP%/caption-fix-check/rskM0JyromY_recovered_en.mp4` (no CJK in ASS).
  The normal library clip has not been replaced or published.
- **Review learned voice sources (2026-12-11):** Voices cards now open a sample
  dialog with short playback, source title/clip name, timestamped YouTube link,
  match score and Remove. `people.json` keeps source records aligned with voice
  prints; excerpts live under `voices/samples/<person id>/`. Older prints remain
  readable with an unknown-source note. Miko, Suisei and Fubuki were relearned
  locally with source records and snippets; Miko retains three older unknown
  prints, one of which is flagged low (0.75). The local app server was restarted.
- **Caption translation model choice (2026-12-11):** Caption translation can use
  `TRANSLATE_MODEL` separately from `OLLAMA_MODEL`; the Clip a video job can override
  it in More caption options. That field is hidden for source-language captions.
  Translation caches and clip reuse include the model. A 50-second Japanese collab
  sample favored the existing `gemma4:12b` default for accuracy and reliability;
  the larger models were slower on cold runs and sometimes invented meaning or
  returned an invalid line count. The two unused candidates were removed locally.
- **More title designs (2026-12-11):** Six added `TITLE_DESIGN` values: meme,
  marker, duotone, news, comic, glow. `captions.title_dialogue` uses the same
  safe layout title areas, gives the new styles larger headline sizing, wraps
  them to at most three lines, uses a CJK title font when needed, and keeps
  headline/pills/plain valid. The Design dropdown previews the revised looks.
  Reviewed PNGs, CJK examples, and `contact_split.png` / `contact_landscape.png`
  are in `%TEMP%/clipping-title-design-samples`. No real clip was published.
- **Pick times only in the app (2026-12-11):** The Clip a video page opens
  directly to Pick times and has no mode switch or other mode panels. Older
  browser drafts and saved edits open in Pick times. The Most replayed and
  Whole video processing modes remain available in the Python API and CLI.
- **Clip options panel (2026-12-11):** Main choices are Format, Captions,
  Caption language and AI titles. Spoken language, transcription and the
  translation model are in a remembered "More caption options" disclosure;
  Title style appears when AI titles are on, with Font and Background under
  a remembered Customize button. Choices and saved edit values still use the
  existing controls. Only `pipeline/app.html` changed for this UI work.
- **Supabase live (2026-12-03):** Project `clipping-pipeline`
  (ref `vvhidtkabpblqzkkkofl`, Singapore, free plan) in the user's org.
  `supabase/schema.sql` applied. Auth Site URL `https://klipmoment.fyi`, redirect
  `https://klipmoment.fyi/**`. Owner auth user created (magic-link login, random
  unused password); its UUID is `SUPABASE_OWNER_ID` in `.env`. `.env` now holds
  `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY` (legacy service_role JWT, written
  without being displayed), and `SUPABASE_OWNER_ID`. Import applied and
  verified: clips 61, edits 3, accounts 2 (incl. `_social_accounts`),
  discover 1; calendar/stats/links empty. Local CSV/JSON kept as backup.
  Clipping Studio must be restarted to switch to Supabase.
- **Companion site live (2026-12-03):** Vercel project `klipmoment`
  (team mikecoas-projects) serves `public/` + `api/config.js` at
  https://klipmoment.fyi and https://klipmoment.vercel.app. Deployed with the
  Vercel CLI (`npx.cmd vercel@latest deploy --prod`, logged in on this PC);
  `.vercelignore` uploads only `public/`, `api/`, `vercel.json`, and
  `vercel.json` sets `framework: null` (otherwise Vercel detects Python). The
  Vercel GitHub app is installed on this repo only. Vercel env holds only
  `SUPABASE_URL` and `SUPABASE_ANON_KEY` (Production + Preview). Anon REST
  reads of `app_records` are refused (401). Supabase redirect allow-list has
  both site URLs. Terms/Privacy moved from the Cloudflare Pages project
  `klipmoment` into `public/` (same /terms, /privacy URLs; privacy now
  mentions Supabase). Cloudflare DNS: apex `A 216.198.79.1` DNS-only (Pages
  custom domain removed); `postiz` tunnel and TikTok TXT untouched.
  Next: user tests magic-link sign-in and restarts Clipping Studio.
- **Send clips folder navigation consistency (2026-12-03):** The breadcrumb
  now calls its root "All clips", matching the folder tree. It stays on one
  line and truncates long folder names with a tooltip for the full name, so
  video titles no longer jump to a second breadcrumb row at narrower widths.
- **Accounts and set profiles for Telegram (2026-12-03):** Send clips now
  places Accounts and Set profiles panels above Telegram bots. Accounts
  register YouTube/TikTok posting labels, saved in the existing accounts
  collection/`accounts.json`; they do not authorize platform analytics yet.
  A set profile contains one or more accounts, an assigned saved Telegram bot,
  optional streamer sources, and brand hashtags. Manual Send clips requires
  the user to choose one or more saved profiles. Each profile sends to its
  assigned bot and includes posting text for its registered platforms. The
  confirmation lists the exact profile/bot destinations. Manual profile sends
  use the saved bot registry directly, so `.env` overrides cannot silently
  change the selected destination. Clipping and joining
  no longer automatically send to Telegram, so choosing a profile is required
  for app deliveries. No real message was sent in tests; fake bots verified
  separate destinations and platform text. Bot tokens remain in the local
  encrypted registry and are not copied to account profiles or Supabase.
- **Bot form visibility (2026-12-03):** The user has registered the Windah
  bot and wants the large Add or update form shown only on demand. Send clips
  now shows saved bots and an Add bot button by default. Each saved bot has
  an Update button that opens the form with streamer and chat ID filled; the
  token must be entered again to replace a route. Saving or Cancel collapses
  the form. The registration token remains outside the repo.
- **Telegram bot panel styling (2026-12-03):** Refined the Send clips bot
  manager after the user's screenshot: separated the three setup steps,
  aligned the streamer and token fields, placed Find my ID beside the chat
  field, gave the save/status row its own space, and styled the password field
  consistently in light and dark themes. The local backend may still need
  reopening for the registration API; no bot was registered by this styling
  change.
- **One-time local Telegram bot registration (2026-12-03):** Send clips now
  includes a Telegram bots panel to choose the exact streamer channel, paste
  its BotFather token, find a private chat ID, and save or remove the route.
  Tokens are encrypted with Windows DPAPI in
  `%LOCALAPPDATA%\ClippingStudio\telegram_bots.json`, outside the repo; bot
  metadata is listed without exposing tokens. Manual profile sends use the
  selected saved bot. Existing complete `.env` routes remain for legacy CLI
  delivery. The older Posting account label field has been replaced by
  account registration and profile selection.
  Setup itself sends no clips. Python syntax and isolated fake-token
  tests pass. The running local backend may be stale; ask the user to reopen
  Clipping Studio. The user has since registered the Windah bot through the
  panel. The private website bot manager remains future work after secure
  cloud auth and PC sync are available.
- **Active cloud migration work (2026-12-03):** Added a Supabase
  metadata store and guarded import for clip rows, saved edits/timestamps,
  posting calendar, statistics, account and discovery settings, and analytics
  links. The
  local app switches away from CSV/JSON only when all three SUPABASE settings
  are configured. Existing local files remain untouched as a backup. A private
  Vercel companion in `public/` shows the weekly calendar, performance,
  finished clip details, and saved edit names after Supabase email sign-in.
  Added a local upload-link flow and public YouTube statistics refresh;
  TikTok statistics still need approved API access. Local tests and syntax
  checks pass. The user has a Vercel account but no Supabase project yet;
  neither CLI is signed in here. The user still needs a Supabase account.
  A Windah private Telegram bot was created, and its private chat ID was found
  with `getUpdates`. The user can register the token, streamer, and chat ID in
  the new local bot panel; none are stored in this repo.
  No migration, deployment, or Telegram send occurred.
  Do not add credentials to the repo or send real clips during setup.
- The user also requested a UI pass across every page, especially the Send
  clips rows and Performance form shown in screenshots. The local UI now uses a
  seven-column clip row so the link action stays beside Play, groups clips in
  readable cards, gives Performance a labeled connection panel, and uses
  compact four-tab navigation on phones. Global spacing and Find clips controls
  were refined; the companion site uses the same warm palette. Desktop and
  phone browser previews were inspected without sending clips.
- **Future Telegram website manager request (2026-12-03):** The user wants to
  add a bot for another streamer directly from the private website, with a
  short guided flow. Design this after Supabase auth and PC sync are live:
  create a streamer route, accept a bot token securely, guide `/start` and chat
  ID discovery, show connection status, and let the PC perform delivery.
  Never put bot tokens in browser-readable Supabase records or site JavaScript.
  For now, the local Send clips page and README give short `.env` setup steps.

- **Next session reminder, for either Codex or Claude Code:** Publish a private
  companion site on Vercel at klipmoment.fyi and migrate saved edits, timestamps,
  finished clip metadata, and schedule data from local CSV/JSON to Supabase.
  Keep local video processing on the PC. Set up Telegram delivery with the
  owner's bot credentials, then work on connecting YouTube/TikTok channels for
  cross-device performance analytics. These are requested follow-up projects,
  not completed work. The user chose a handoff reminder rather than a timed alert.

- The local **Send clips** page now offers Telegram delivery only. The old
  destination picker and Postiz scheduling controls are gone from this page.
  The calendar summary is always visible at the bottom of Send clips, even with
  no selection. It starts expanded in a weekly, hourly timetable (24 rows,
  7 day columns); Week/Month, arrows, and Today navigate it. The disclosure
  state is remembered locally. It shows confirmed Telegram reminder dates from
  `Desktop/Clipping/posting_calendar.json` and proposed dates for selected
  clips. Successful Telegram deliveries update that local JSON (latest date
  per clip, no credentials). Older Telegram batches sent before this file
  existed cannot be reconstructed from receipt markers. Proposed clips have
  editable date/time rows. Videos per day is 1–6 (default 1, remembered locally). Suggestions
  use the highest historical view hours when the saved stats meet the existing
  threshold, or starter hours otherwise, and avoid filled days from confirmed
  reminders; they are heuristics. Manual changes
  are remembered in browser storage until changed again. The reviewed times
  go to Telegram as calendar reminders when the user confirms the send;
  videos and posting details arrive immediately, and uploads remain manual.
  Existing Postiz code is retained for older data and the separate Performance
  page. Manual Telegram sending uses the locally registered bot assigned to
  each selected set profile.
- The local UI now has a separate Performance tab. The existing statistics card
  was moved out of the publishing pane and given responsive inner cards. It
  currently reads the existing Postiz statistics endpoint; it needs a new data
  source for manual YouTube and TikTok uploads.
- Proposed remote companion is a private, names-only calendar at klipmoment.fyi.
  Keep clipping and Telegram delivery on the PC. Sync only schedule metadata and
  later analytics to a cloud database after authentication is configured. No
  Vercel or Supabase project has been connected or deployed yet.
- The Windows launcher identifies an idle old server by its Python module and
  the HTML it serves, even when its command line has no repository path. It
  compares the app.py hash to restart stale instances. It starts Docker and
  Postiz only when START_POSTIZ=1 is set in the launcher environment.

- Manual YouTube/TikTok workflow: register accounts, a bot, and a set profile
  in the local Send clips page. Choose profiles and clips explicitly before
  sending. The app includes posting text for the platforms in each selected
  profile and an optional importable reminder calendar. App clipping and
  joining do not automatically send clips.

- The old Python server on `127.0.0.1:8765` rejected newer API actions. Duplicate
  stale listeners were removed; the current repo app is now running on the port.
- Find Clips accepts a TikTok clip URL and tries to find the original YouTube
  moment. Example `7714506948875570439` downloaded and transcribed; 24 Windah
  uploads were checked, but no transcript match was strong enough to report.
  Do not show unrelated candidates as verified matches.
- `Desktop\Clipping\edits.json` now has two valid saved edits: GTA #2 (13
  ranges, restored from its previous saved snapshot) and GTA #1 (12 ranges,
  groups A/B/C inferred from its 3 joined MP4s). A malformed blank record from
  an earlier recovery write was removed. The #1 grouping is reconstructed and
  should be reviewed before rerendering.
- Manual Save now queues named snapshots in browser localStorage if the app
  server disconnects, then retries syncing them when the server is back. Saved
  edit snapshots also include title font, background, and design.
- Saved edits now have a Rename action. The app uses `/api/edits/rename` to
  update only the saved name, preserving the snapshot and original save time.
- `CAPTION_SPEAKERS=streamer` is now the local and project default. The app was
  restarted and `/api/config` confirmed `caption_speakers: streamer`. Do not
  commit `.env`.
- Pick times joined groups omit their member clips from exported files;
  ungrouped ranges still export individually. Progress counts joined and solo
  outputs together.
- Joined Pick times ranges now use a single group title for the whole output;
  member title controls are hidden while joined, and member videos are rendered
  without individual title overlays. The group title appears at the start.
- Pick times groups now have a Preview button that plays their ranges sequentially
  in the chosen order. Grouping ranges automatically creates a joined output, so
  the separate combine checkbox is hidden in Pick times; it remains for other modes.
- Find Source now refreshes old video-cache entries with no captions after six
  hours, since YouTube may generate captions later. The TikTok source channel is
  explicit beside the TikTok link and is remembered per streamer; Windah's saved
  channel is the default. TikTok results are keyed to that channel so changing it
  triggers a new lookup. The example Dunia Games TikTok now matches Windah's GTA 6
  Gameplay #16 at 3:31:24–3:31:53 (score 0.35); its local match cache is updated.
- Find Source styling now gives the TikTok source-channel field its own full-width
  row and gives source-match cards a single-column layout with wrapped actions.
- Find Clips now uses one registered source-channel picker for TikTok source
  matching and clip searches. The picker contains saved channels only; Register
  channel adds a display name and YouTube link/handle. Windah Basudara's saved URL
  is `https://www.youtube.com/@WindahBasudara`.
- The source-channel picker has an app-styled Unregister action. It removes that
  streamer's registered channel and clipper list from `discover.json`; generated
  clips are unaffected. A confirmation explains the scope before removal.
- The Windows launcher compares the running server's source hash; if
  it detects an older app server on port 8765, it restarts it only when the listener
  is Python running `pipeline.app` from this repository, including the earlier
  Python 3.11 launcher form.
- Specific clipper controls are collapsed into an optional panel with a selected
  count; its open/closed state is remembered in browser storage.
- The collapsed panel is labeled for the currently selected streamer, and its
  helper text explains that each streamer's clipper list is saved separately.
- Title overlays offer headline, pills, and plain designs. Find Clips playback
  buttons identify source and clipper.
- Latest local caption-default changes are in `.env.example`, `README.md`,
  `pipeline/app.py`, `pipeline/clip.py`, `pipeline/run.py`, and this file.

## Recent repository state

- Voice sample additions (2026-12-11): Added timed video parsing, background
  preview/status/audio/confirm APIs, match threshold and explicit override,
  unsampled channel additions, token expiry, a 20-sample cap that protects
  manually added sources, and CLI commands. `tests/test_voice_add.py` and
  updated `tests/test_voices.py` cover selection, refusal, trimming, alignment,
  and expiry. Committed in ddf8324.

- Caption translation retries and validation, short-window ASR gap recovery,
  onset snapping, and `CAPTION_LEAD` are in `pipeline/translate.py`,
  `pipeline/bilingual.py`, `pipeline/captions.py`, and `pipeline/clip.py`.
  Regression tests are in `tests/test_caption_language_voices.py`.
- Voice source review (2026-12-11): Added source-aligned sample storage and
  snippet cleanup in `voices.py`, enrollment provenance and excerpts in
  `enroll.py`, voice sample API routes in `app.py`, and the Voices sample dialog
  in `app.html`. `tests/test_voices.py` covers trimming, removal cleanup and
  invalid audio API paths. Browser preview played a Miko excerpt and checked
  its YouTube link. No real clips were published. Changes remain uncommitted.
- Translation model comparison (2026-12-11): `gemma4:12b`, `gemma4:26b`, and
  `qwen3.6:35b-a3b` took 9.3/17.4/39.1 s on the first 50-second clip pass and
  8.6/32.1/17.5 s on a repeated pass. After explicitly preloading each model,
  translation took 1.6/3.3/2.2 s; Qwen returned the wrong line count on that
  warm run. The larger models did not show a clear quality gain. The app exposes
  a per-job model setting; the cache and render manifest track the selected
  model. README and `.env.example` explain the setting. All 73 unit tests pass.
- Title designs (2026-12-11): Six ASS opening title treatments and matching
  preview styles added in `pipeline/captions.py` and `pipeline/app.html`.
  Enlarged all six after visual review; meme now uses all caps and a heavy
  outline, marker uses offset angled swipes, duotone has a stronger outline,
  news has a readable red tag, comic scales its card and tail, and glow has
  a crisp white core with layered colored light. Preview styles follow these.
  `tests/test_layouts.py` covers generated ASS for both frame shapes, long
  Latin titles, and Japanese. Re-rendered and inspected each design in 9:16
  and 16:9, plus meme/comic CJK examples; two contact sheets are in the temp
  sample directory. All 73 unit tests pass.
- Pick times UI (2026-12-11): Removed the three-mode switch, Most replayed
  and Whole video panels, and their browser-side wiring. README now describes
  Pick times as the app flow. Browser preview loaded QSPPyA1736U and accepted
  0:07:10-0:07:40 without rendering; a remembered Whole video draft reopened
  as Pick times. No console errors. All 72 unit tests passed. No Postiz post.
- Clip options layout (2026-12-11): Captions and Caption language share a row
  on wide screens, technical caption fields start collapsed, and the AI title
  style is conditional. Browser checks at 1280 and 400 px covered disclosure
  toggles, saved values after reload and no horizontal overflow. All 72 unit
  tests passed. No server restart was needed; it served the edited HTML fresh.
- VidGen was removed on 2026-12-10 at the user's request (revert commit 1946f27): no
  VidGen code, ComfyUI install, VidGen models or projects remain. Clipping is unchanged.
- Translation grammar (2026-12-11): `translate.sentences` no longer splits a CJK sentence on
  zero-gap voice flicker (`_one_voice` majority; `_fragment` <4 CJK chars merges), 3×MAX_WORDS
  for CJK; `drop_repeats` drops a line equal to one of the previous 3 (Whisper loops);
  `_ollama` sends {title, lines:[{speaker, text}]} with a fan-subtitler prompt (accepts dict
  replies); `translate_words(..., title=, names={voice: name})` from `clip._voice_clip`.
  `captions._chunks` now starts a new caption after any sentence end (. ! ? too).
- Voice accuracy pass (2026-12-11): the old profiles were learned from collab streams
  (Miko/Suisei 0.88 alike); learned from solo stretches they're ~0.4-0.45 alike and 97% of
  held-out turns classify right (pyannote embeddings; SpeechBrain ECAPA and demucs vocal
  separation were tested and did NOT help, so they were removed). `enroll.sample`: 2×45 s
  portions of up to 4 videos, parallel yt-dlp range downloads (audio arrives ~real-time),
  `main_voice` (dominant ≥60%) per portion, `recurring_voice(portions)` across ≥2 videos.
  `voices.profile` = mean of samples, `score` = cosine to it. `speakers.turn_voices(dir,
  people)`: per-turn "p:<id>" keys when clearly one of the video's people, else "v:<label>";
  `voice_test/voice_prints` take people; `captions.smooth_voices` merges stray 1–2 word runs.
  `CAPTION_SPEAKERS=colors` (data style "colors": one colored line, no pictures); one visible
  voice -> plain build_ass "all". App: Voices tab (`data-view="voices"`, learn/relearn/forget),
  captions settings only link to it.
- Voice library v2 (2026-12-11): ONE global library `<library>/voices/people.json`
  `{people:[{id,name,color,samples,handle,channel_id,channel,avatar,sampled_from,core_samples}],
  skipped:{handle:{date,why}}}` (migrates the old per-channel files on first load).
  `pipeline/enroll.py`: `prepare_video` (called in clip.process for voices mode; probes the
  video once, caches `voice_handles` in the manifest) samples the uploader + description
  @handles (`tagged_handles` skips social/official lines) via `sample()`: yt-dlp flat
  listing of /@h/streams (then /videos), 180 s bestaudio from 40% of up to 3 videos ≥15 min,
  `speakers.diarize_file`, `recurring_voice` (needs ≥2 videos, or ≥55% talk with one),
  avatar 'avatar_uncropped' -> voices/avatars/<id>.png. Clip data stores `people` (ids in
  the video; matched first). `captions.build_voice_rows`: a row per voice, left-aligned
  `n1\pos`, room for the picture; `voices.burn` overlays ring avatars with ffmpeg
  enable=between(). Unknown voices white; CAPTION_VOICE_COLORS UI removed. App: POST
  /api/voices/sample {handle}, GET /api/voices/avatar?id=, people endpoints global.
- Named voices (2026-12-11, superseded by v2 above): `pipeline/voices.py` — per-channel library
  `<library>/voices/<Channel>.people.json` (people: id, name, color, samples ≤8; migrates
  the streamer voice-print as "Streamer"). In voices mode `clip._voice_clip` renders a
  captionless base (`clip_XX….base.mp4`), saves words + per-voice summaries
  (`.voices.json`: keys "v:<diarization label>", seconds, longest sample, embedding from
  `speakers.voice_prints`) and burns colored captions (`voices.burn`, build_ass
  colors=…). `voices.resolve`: overrides (person id / "hide") else one-to-one
  voice-print matching (`auto_matches`, VOICE_MATCH 0.55). App: GET/POST
  /api/voices/people, GET /api/voices/clip?file=, POST /api/voices/assign (re-burn ~10 s
  + copy to library); "Who's speaking" panel on clip cards, "People talking"
  (SPEAKERS_NUM -> pyannote num_speakers, part of the speakers.json cache) and "Saved
  voices" in caption settings. Tested on Miko's stream: Miko recognized at 0.93, a
  named guest recognized in the next clip at 0.62.
- Caption sync for other languages (2026-12-11): the WhisperX aligner drifted for
  Japanese (measured 3.3 s mean, up to 18 s: its alignment model lacks most kanji), so
  videos outside TRANSCRIBE_LANG are now transcribed with Whisper's own word times
  (`bilingual.transcribe(..., game=None, use_prompt=False)`, tag "lang=xx whisper-times");
  a re-transcription check of 2.5 s windows found 9 of 15 sampled words at their time,
  the rest mostly within ~1 s. `caption_words` only rebuilds from characters for
  run-on CJK "words" (>12 chars). Clip names: `_words_text` / own-words use
  `join_words`; `_caption_from_text` cuts Japanese at the first sentence mark (<=40
  chars); `export.safe_name` only backs up to a space near the limit.
- Spoken language per video (2026-12-10): a Japanese stream got no captions because
  TRANSCRIBE_LANG=id (+ Indonesian prompt, GAME_LANG=en) forced Whisper to Indonesian. Now
  `clip.spoken_language()` uses SPOKEN_LANG (app "Spoken language": "From the video" =
  YouTube's language from video_info, else "auto") and the prompt/game language only
  apply when it equals TRANSCRIBE_LANG; non-home languages add `lang=` to the Whisper
  cache tag. CJK: ClipsAI makes Japanese one giant "word" (no spaces), so
  `captions.caption_words()` rebuilds per-character words from char_info; `join_words`
  puts no space next to CJK; `_chunks` measures CJK as full width and breaks after
  sentence punctuation; CAPTION_CJK_FONT (Yu Gothic UI Bold). Tested on Miko's stream
  (w9NibF88lIc, 1:29:45-1:30:35) in Japanese and English captions.
- Caption language and voice colors (2026-12-10): `pipeline/translate.py` translates a
  clip's caption words into CAPTION_LANG (default "en"; "source" = as spoken) with the
  local Ollama model, sentence by sentence (end punctuation, a 0.8 s pause, a new voice),
  spreading the translated words over each sentence's time; cached in work/_translate;
  falls back to the spoken words. CAPTION_SPEAKERS=voices colors captions per voice:
  `speakers.voice_test` labels words "streamer" (voice-print) or the diarization label,
  `captions.voice_order` puts the streamer first, `voice_colors()` reads
  CAPTION_VOICE_COLORS; groups never mix voices and the spoken word is scaled 114%.
  Clips record caption_lang/voice_colors and are re-rendered when they change. App:
  "Caption language" select and a custom-drawn "Voice colors" picker (localStorage
  "voiceColors", "captionLang").
- Clip formats (2026-12-10): `captions.LAYOUTS` adds `split-top`, `blur`,
  `landscape` (1920x1080), `square` (1080x1080) beside split/center/track, with
  `captions.frame(layout)` placing captions, titles and game lines per frame
  (build_ass/title_dialogue take `layout`). The app's "Format" dropdown (with a
  diagram) sends LAYOUT per job. A non-split clip is a separate clip: work file
  clip_XX_<layout>.mp4, manifest entries kept per layout (and re-rendered when the
  layout changes), clip_id `<vid>@<start>-<layout>` (`export.clip_id_for` /
  `moment_start`; joined ids stay `@<start>j<hash>`), library name
  `<time> - <title> (<layout>).mp4`. combine() joins only the current LAYOUT's
  clips (landscape -> 16:9 join). Covers use the clip's shape. Tested: all new
  formats rendered from a copied section (titles and captions placed right).
- Transcription model choice (2026-12-10): `pipeline/asr.py` adds Cohere Transcribe
  2.0 (CohereLabs/cohere-transcribe-2.0, transformers `cohere_asr_v2`, needs
  transformers >= 5.27; the venv was upgraded 5.24.1 -> 5.27.0 and `doctor --gpu`
  still passes) beside WhisperX. `TRANSCRIBE_ENGINE=whisper|cohere`, also the app's
  "Transcription" dropdown (job setting, draft, localStorage "engine"). Audio is cut
  into <=30 s pieces at quiet points, generated with `return_alignment_logits=True`
  and timed with `processor.align_word_timestamps`, then turned into the same
  ClipsAI Transcription. Cohere supports only 14 languages (no Indonesian); the
  app warns under the dropdown using the video's YouTube language (video_info
  "language"), TRANSCRIBE_LANG and GAME_LANG. Tested: on Windah audio it is
  unusable (translations, katakana, skipped speech); end-to-end clip render works.
  Each model's transcript is kept as transcript.<engine>.json(+.model), and clips
  record "transcriber" so switching re-renders them.
- Pick times "Recommended" and "Clipped by others" (2026-12-05):
  "Clipped by others" (#otherPanel) reuses the Find clips page's clips-of-this-
  video scan (/api/discover/from-source[-status], cached in
  work/_discover/fromsource) with the clippers ticked for the video's channel.
  "Recommended" (#recoPanel, top, starts open) lists parts that 2+ of the five
  lists agree on: each caption/comment/others/chat moment is a seed, a list
  agrees when one of its moments covers half of the shorter of the two (Top
  moments only support, never seed), one row per part (seeds overlapping a
  pick by 30% are dropped), ranked by lists agreeing then summed scores.
  Re-rendered via queueReco() from syncMoments().
- Comment timestamps (2026-12-05): `pipeline/comments.py` reads the top 600
  YouTube comments (yt-dlp getcomments, no video; ~15 s) and turns times
  viewers wrote ("7:10 nih buat klip") into moments: votes weighted by
  1 + likes (split across a comment's times), clustered within 30 s, moment
  = tag − 6 s to tag + 38 s, snapped to sentence breaks via `chat.snap`,
  score on a log scale. The uploader's own chapter lists are ignored. Cached
  in work/_comments/<id>.json; endpoints /api/comments/{start,status}; Pick
  times panel "Tagged in comments" (#commentPanel). Works on Windah's
  streams (QSPPyA1736U: 89 of 600 comments tag a time; top = 7:10).
  Top moments and the three scan panels (captions, chat, comments) start
  collapsed on app open and on every video load (foldMomentPanels); click a
  title to open one, and pressing a panel's scan button opens it. Every row in Top moments and the three scan
  lists has a ▶ (rowActions/syncPlaying): plays just that part in the player
  (scrolls it into view), turns into ■ while playing, back to ▶ when paused.
- Chat spikes, Telegram buttons, compilations (2026-12-05):
  - `pipeline/chat.py`: Pick times "Chat spikes" downloads only the YouTube
    chat replay (yt-dlp live_chat), weights laughs x2 / hype x1.5 per 10 s,
    finds lifts over the 5-minute median, moment = peak-40 s..peak+10 s,
    snapped to sentence breaks. Cache work/_chat/<id>.json. Windah's own
    streams have no chat replay (checked both); tested on a public stream
    (EK1tud7vqSc, 5.8 MB, ~15 s).
  - `pipeline/telegram_buttons.py`: delivered videos carry ✅ Posted / ⏰ +1
    day / ❌ Skip per platform (callback data `cs1|p|y|<clip>`). `POLLER`
    (started in app.main, TELEGRAM_BUTTONS=1) short-polls getUpdates for saved
    bots every 3 s, accepts taps only from the bot's own private chat, updates
    calendar targets (`posted` / `skipped` / moved `when`) and sets clips.csv
    status posted when every platform is done. find_chats pauses the poller and
    merges /start chats it already read (`SEEN`).
  - Compilations: Join has a "YouTube compilation" layout (`--layout
    horizontal`): 1920x1080, each clip over a blurred copy, no joined title;
    chapters saved in work/_chapters/<hash>.txt and appended to the YouTube
    description by `combine.with_chapters` (app preview + Telegram). "Best of
    the week" in the Send bar ticks up to 10 clips of the newest week.
  - Tests: `tests/test_chat_buttons_compilation.py`.

- Send clips layout (2026-12-05): numbered flow (1 Tick clips, 2 Schedule
  and send). Accounts, Set profiles and Telegram bots sit inside one folded
  `#sendSetup` row (opens itself when a bot or profile is missing). At
  >=1280px `#sendDock` (profiles, calendar, cover option, Send) is the sticky
  right column at 54%; the folder tree becomes a "Folders" dropdown
  (`#treeToggle`, `setTreeOpen`). "ready" badges are hidden; clip rows are one
  line. The Make clips Progress card stays hidden until a job runs. A text
  overlap/overflow audit passed on every page at 390, 1000, 1280, 1536, 1920.

- AutoClip-inspired features (2026-12-05), all local, nothing auto-posts:
  - `pipeline/moments.py`: Pick times has "Moments from captions". Ollama
    reads YouTube captions in 8-minute blocks (1-minute overlap) and rates
    hook/complete/packed; score = .4/.3/.3. Background `SCORER`, resumable
    cache in `work/_moments/<id>.json`. API: POST /api/moments/score|stop|edges,
    GET /api/moments/status. A real block took ~11 s on gemma4:12b.
  - Sentence edges: word times from json3 captions (`titles.caption_words`);
    a break is a >=0.9 s pause (MOMENT_PAUSE) or . ? !. Range rows show
    "Full sentences" / "Starts mid-sentence" with a Snap button (0.1 s times).
  - Job steps: `app.steps()` gives Download/Voices/Transcribe/Render/Save/Join
    states from the log; `Job.last` + POST /api/retry re-runs a failed or
    cancelled clipping/join job (never Telegram/Postiz), reusing saved work.
  - Calendar: "Plan this week" fills free posting slots (stored in
    localStorage `postingSlots`, weekday 0=Mon + HH:MM) with unsent clips, with
    Undo. Chips drag to future cells; a sent reminder moves per platform
    (target `when` override) via POST /api/calendar/move|remove, and the bot
    gets a reply to the clip's video. Targets now store the bot's saved name
    and the video message id (never a token).
  - Covers: `pipeline/covers.py` picks the loudest half-seconds after the
    title, renders the title card on the frame with the clip's title style
    (work/_covers). Send clips details have a cover picker; "Send a cover image"
    (default on) sends the pick, else the loudest frame, as a document.
  - Tests: `tests/test_clip_tools.py`.
- App pages are up to 2000px wide (was 1360px) with 28px side padding
  (16px on phones). Docked Send layout: 220px folder tree; between 1280 and
  1700px clip rows use the two-line layout.
- At >=1280px the Send clips section is a two-column grid: #schedulePreview
  docks sticky in the right column (compact 7-day week, chips stack thumbnail
  over text); below that width the original stacked layout is unchanged.
- Motion system in app.html (end of <style>): tokens --ease-out/--ease-in/
  --ease-move and --t-* durations; full reduced-motion off switch. Dialogs
  use showModal()/dismissModal() (enter/exit animation, focus restored).
  Main tabs have a sliding pill (placeViewsPill). Calendar: newly added clips
  switch to their week, glide into view and pop/glow (scheduleFlash), week/
  month navigation slides (scheduleSwap), new errors shake (shakeIfNew),
  picker supports arrow keys. Expanding <details> animate only on open.
- Calendar entries are per platform account. `record_calendar` stores
  `targets` [{platform, account}] (merged across set profiles sent at the same
  time); proposed clips use the selected profiles' accounts. Each chip has a
  YT/TT badge and opens platform-specific text (YouTube title/description/tags
  or TikTok caption). `post_preview` now returns `youtube_title` and
  `youtube_tags` (shared `telegram_delivery.youtube_tags`). Reminders sent
  before this have no targets and show as one chip.
- Posting calendar: future week/month cells show "+" on hover; clicking opens
  an app-drawn clip picker (search, thumbnails, editable HH:MM) that ticks the
  clip and pins it to that slot via `scheduleManual`. The week view has a
  full-width current-time line with the time above it on the left.
- Posting calendar entries show a frame from the clip (a muted `<video>`
  thumbnail via /media). Clicking one opens an app-drawn panel with playback,
  date/status, channel, folder, title, and the YouTube/TikTok post text from
  /api/post-preview; proposed entries offer "Edit time".
- Send clips: the Posting calendar now sits above Send to Telegram so the
  suggested schedule is reviewed before sending. The companion site's
  Finished clips table shows each clip's folder (batch).
- Cloud clip rows carry `on_pc` ("1"/"0"), refreshed on every cloud clips
  write and when the library loads; the companion site hides `on_pc == "0"`
  rows (clips whose MP4 was deleted), matching the local library.
- The Supabase importer now preserves the account registry alongside set
  profiles; an isolated regression test covers this.
- Matched the Send clips breadcrumb root to its folder tree and kept long
  paths on one line with ellipsis.
- Added account registration and profile assignment above the saved bot list.
  Removed the free-text posting label from Send clips; profile selection is
  required by the UI and server for manual Telegram sends.
- The registered bot list now stays visible while the add/update form starts
  collapsed; Add bot and per-route Update open it explicitly.
- Refined the Telegram bot form layout for desktop and phone widths and fixed
  its password input's inconsistent browser styling.
- Added the local Telegram bot manager, guarded API, and DPAPI-backed registry.
  The README now leads with the one-time in-app flow. Fake-token registry and
  chat-lookup tests pass; no real clip or Telegram message was sent.
- On 2026-12-03, the Windah bot's current token was validated with `getMe`
  and a fresh private message exposed the user's chat ID through `getUpdates`.
  No bot message was sent and no credential or chat ID was saved to the repo.
  A token-shaped value briefly entered an uncommitted README example; it was
  removed and verified absent from the committed version. If it was real,
  rotate it in BotFather.
- Send clips now shows Telegram setup guidance when no bot route is configured,
  replacing an obsolete hidden Postiz setup panel. The shared README explains
  how to add more streamer bots using unique suffixes in local `.env`.
- The 2026-12-03 work adds `pipeline/cloud_store.py`,
  `pipeline/migrate_supabase.py`, `pipeline/channel_analytics.py`,
  `supabase/schema.sql`, the Vercel site, and local app changes. Four
  isolated tests pass for cloud-backed clip rows, isolated CSV behavior,
  timestamp migration, and URL validation. The local library currently has
  61 clip rows and 2 edits;
  no existing posting calendar or stats records. Review the diff and finish
  live setup before calling the migration complete.
- The UI refinement fixes the attached Send clips row wrap and Performance
  form layout. Browser previews at 1280px and 390px showed all four local
  pages rendering; no live upload, Telegram delivery, or Postiz post was made.
- Weekly calendar work updates `pipeline/app.html` to default to seven day
  columns with one-hour windows, while retaining the month view and moving the
  collapsible calendar to the bottom of Send clips. README and handoff updated.
- Always-visible calendar work adds `pipeline/posting_calendar.py`, records
  confirmed reminders at the end of Telegram delivery, loads them with
  `/api/publish-info`, and merges them into the UI calendar. Tested round-trip
  persistence in an isolated temporary library and checked that a new
  suggested slot avoids a saved reminder. No live Telegram send was made.
- Scheduling-calendar work changes `pipeline/app.html`, `README.md`, and
  this handoff. One-off checks covered 1, 2, 3, and 6 clips per day, manual
  overrides, and historical-hour selection. The isolated localhost server
  could not be reached for a visual browser preview; it was stopped. No real
  Telegram delivery or Postiz post was made.
- Telegram delivery uses the existing library and description templates, with
  per-message receipts in work/ and automatic size reduction for large videos.
  Named TELEGRAM_STREAMER_* routes override the default bot per exported channel;
  receipts and calendars are scoped to the private bot conversation.
  With a configured Telegram chat the Windows launcher skips Docker/Postiz.

- Previous playback work is in pushed commit `46bd9a8`; source and clipper
  videos played in the browser after the iframe/proxy fixes.
- Commits `3cc93ef`, `5f31c63`, and `530a88a` add source lookup, joins, saved
  edit recovery, offline saves, and Rename.
- Caption-default changes were committed in `5e2509e`. Never stage `.env`.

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
