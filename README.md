# Clipping Studio: yt-dlp → ClipsAI → Telegram

```
YouTube URL
   │  yt-dlp  (pipeline/fetch.py)
   │    whole video, or --peaks N: only the N "Most replayed" moments, or exact ranges
   ▼
work/<id>/source.mp4 + manifest.json
   │  ClipsAI (pipeline/clip.py)
   │    WhisperX transcript → ClipFinder topic segments → pick the one nearest the peak
   │    → MediaEditor.trim
   │  layout + captions (pipeline/captions.py)
   │    split (gameplay + facecam) | track (ClipsAI face tracking) | center
   │    WhisperX word timings → .ass subtitles → one ffmpeg pass → 1080x1920
   ▼
work/<id>/clips/clip_XX_final.mp4
   │  export (pipeline/export.py)
   ▼
Desktop/Clipping/<Channel>/<YYYY-MM-DD> <Video title>/<time> - <caption>.mp4 + .txt
Desktop/Clipping/clips.csv      (or Supabase, once migrated)
   │  Send clips → Telegram bot (pipeline/telegram_delivery.py)
   ▼
Your private Telegram chat: the MP4, its YouTube/TikTok text, and a reminder calendar.
You upload to YouTube and TikTok yourself from your phone.
```

Nothing is posted automatically. Each stage can be re-run on its own and nothing is
redone: downloads are tracked in `work/downloaded.txt`, clips in each `manifest.json`,
deliveries in `work/telegram-receipts`.

## Setup — Windows (NVIDIA GPU, recommended)

In PowerShell, in the project folder:

```powershell
powershell -ExecutionPolicy Bypass -File setup_windows.ps1
```

It installs Python 3.11, Git, FFmpeg (full build, which includes caption support)
and Deno with winget. It then creates `.venv`, installs the CUDA 12.8 build of
PyTorch (needed for RTX 50-series cards), the pipeline packages and Windows'
libmagic, copies `.env.example` to `.env`, and runs the checks. If winget just
installed Python or FFmpeg, close PowerShell, open a new one and run it again
so the new PATH is picked up.

Then fill in `.env` (see **Settings** below) and check everything:

```powershell
.venv\Scripts\python -m pipeline.doctor --gpu
```

On Windows, use `.venv\Scripts\python` wherever the commands below say `python`.

For AI titles, caption-scored moments and game detection, install
[Ollama](https://ollama.com) and run `ollama pull gemma4:12b`. Everything else works
without it.

### Windows troubleshooting
- **`CUDA GPU (PyTorch)` FAIL**: a CPU-only torch got installed. Re-run the
  cu128 step from `setup_windows.ps1`, and update the NVIDIA driver.
- **`Whisper on GPU` FAIL** (CTranslate2, the engine behind faster-whisper, may lag behind
  brand-new GPUs): set `CLIPSAI_DEVICE=cpu` in `.env`. The Ryzen 9800X3D runs
  Whisper `small`/`medium` on CPU at a usable speed; layout, captions and NVENC
  encoding still use the GPU.
- **Out of GPU memory**: lower `WHISPER_BATCH_SIZE` to 8 or 4.
- **"close it in Excel"**: Excel locks `clips.csv` while it's open; close it, run again.

## Setup — macOS

```bash
brew install python@3.11 ffmpeg ffmpeg-full libmagic deno
```

`ffmpeg-full` is for captions: Homebrew's plain `ffmpeg` is built without libass.
The caption step finds `ffmpeg-full` by itself.

```bash
python3.11 -m venv .venv && .venv/bin/pip install -r requirements.txt
```

```bash
cp .env.example .env
```

```bash
.venv/bin/python -m pipeline.doctor
```

On a Mac without an NVIDIA GPU, everything runs on the CPU: fine for `--peaks`,
slow for whole multi-hour streams. `WHISPER_MODEL=auto` picks `small` there, which
garbles non-English captions; for Indonesian set `WHISPER_MODEL=large-v3-turbo`
(close to `large-v3` accuracy, several times faster) or `large-v3` (best, slowest).
Changing the model re-transcribes the next time a video is processed.

## Settings (`.env`)
- `PYANNOTE_AUTH_TOKEN`: Hugging Face token (huggingface.co/settings/tokens, "read").
  Also speeds up model downloads. For `LAYOUT=track`, first accept the terms of
  `pyannote/speaker-diarization-community-1` on Hugging Face.
- `TRANSCRIBE_LANG`: `id`, `en`, … or blank to auto-detect. Whisper uses one
  language per section: with `id` alone, English game cutscene dialogue gets
  *translated* into Indonesian captions rather than transcribed.
- `TRANSCRIBE_PROMPT`: a line written the way the stream talks, mixing its
  languages (see `.env.example`). It makes Whisper keep English lines English and
  Indonesian lines Indonesian. Changing it re-transcribes.
- `GAME_LANG`: the game's language when it differs from the streamer's (`en` for
  an Indonesian stream of GTA). Recommended for such streams: word times then come
  from Whisper itself, which stays in sync across both languages, and a second
  pass without the prompt fills in streamer lines the prompted pass skipped.
- **Spoken language** (app, per job; `SPOKEN_LANG`): the language people speak in the video.
  "From the video" (default) uses the language YouTube gives for it, else the model detects
  it. `TRANSCRIBE_PROMPT` and `GAME_LANG` are tuned for your usual streams, so they only
  apply when the spoken language is `TRANSCRIBE_LANG`; other languages are transcribed
  plainly. Japanese and Chinese captions are built from per-character timings, joined
  without spaces, in `CAPTION_CJK_FONT` (default Yu Gothic UI Bold).
- `CAPTION_LANG`: the captions' language, also **Caption language** in the app. Default `en`
  (English); `source` keeps the language as spoken. Other speech is translated sentence by
  sentence by your local Ollama model (`TRANSLATE_MODEL`, falling back to `OLLAMA_MODEL`), and the translated words are spread
  over each sentence's original timing so they still follow the speech. Translations are
  cached by model in `work/_translate`; switching models retranslates and rerenders clips.
  Empty lines, wrong line counts, and Japanese text in English output are retried in smaller
  batches; bad cached responses are ignored. If a Japanese line still cannot be translated,
  rendering stops with an error instead of burning Japanese captions into an English clip.
  **Translation model** in the app can override
  this for a clipping job; leave it blank to use the `.env` setting.
- `CAPTION_LEAD`: show words 0.15 seconds before their transcription time by default.
  For clips with speaker detection, a new utterance that starts late is also moved to its
  detected speech onset. `0` disables the lead; `CAPTION_OFFSET` remains a manual trim offset.
  Whisper retries long detected speech gaps in shorter windows so an omitted opening can
  receive captions. Existing clips are remade when the timing version or lead changes.
- **Named voices** (`CAPTION_SPEAKERS=voices`, **Everyone, with each person's picture and
  color** in the app; or `colors`, **Everyone, a color for each voice (no pictures)**: one
  caption line colored by who's speaking). A clip where only one person talks gets the
  usual captions either way. One voice library for every channel, `<Clipping folder>/voices/people.json`
  (name, color, YouTube handle, profile picture in `voices/avatars/`, up to 20 voice samples
  per person). When you clip a video, its streamer and the streamers tagged in its
  description (`@handles`; social-media and agency accounts like `@hololive` are left out)
  are learned once from their own channel: two 45-second portions (`ENROLL_SECONDS`) of
  each of up to `ENROLL_VIDEOS` (4) of their latest streams, fetched side by side (about a
  minute per person). Portions where one voice does most of the talking count as solo
  stretches, and the voice whose solo stretches recur across their videos is
  theirs; collab stretches are left out so they don't blur the voice-print (`pipeline/enroll.py`, audio kept in `work/_voices`). A handle with no clear voice
  is tried again after `ENROLL_RETRY_DAYS` (30). Learn anyone by hand on the app's **Voices** page
  (which also lists, renames, recolors, re-learns and forgets people) or `python -m pipeline.enroll @Handle`.
  To check what was learned, open **Samples (N)** on a person card. Each sample shows its
  source video or clip, a short playable speech excerpt, a YouTube link at the excerpt's
  timestamp where available, and its similarity to the person's combined voice profile.
  A low match is marked for review; **Remove** excludes that sample and recalculates the
  profile. New samples keep source records in `people.json` and audio excerpts under
  `voices/samples/`; forgetting a person removes their excerpts. Older samples without
  source records say “Source unknown”; **Learn again** records sources for new samples.
  In **Samples (N)**, **Add from a video** accepts any YouTube video, an optional start
  time (`1:23:45`, seconds, or `&t=` in the link), and 1–180 seconds (45 by default).
  The app chooses the speaker closest to the saved voice, shows the match score, and
  lets you hear the exact excerpt before **Add this sample**. A weak match is refused
  unless you explicitly choose **Use main voice anyway**. The preview expires after
  15 minutes. **Learn from 2 more videos** appends samples from unsampled videos on
  the person's channel. Manually added samples are kept when automatic samples age
  out; at 20 samples, remove one before adding another manually. CLI equivalents:
  `python -m pipeline.enroll @Handle --add URL [--start T] [--seconds N]` (listen and
  confirm in the terminal), or `python -m pipeline.enroll @Handle --more`.
  Each speaking turn in a clip is matched to the video's people by its own voice-print
  (`VOICE_TURN_MATCH` 0.45, `VOICE_TURN_MARGIN` 0.1 ahead of the next person), so two people
  the speaker detection lumped together are still told apart; the rest go by speaker
  detection group and are matched to anyone in the library and gets **their color, their round profile picture beside the line, and a
  caption row of its own**: people talking over each other don't cut each other's lines
  off (the one who talks most gets the bottom row; a line stays up `CAPTION_ROW_HOLD`,
  0.8 s, after its last word). Voices nobody knows are white, with no picture.
  Every clip made this way has a **Who's speaking** panel on its card: ▶ plays that voice,
  and "This voice is" names it (a saved person, a new person, hidden, or automatic). That
  re-burns just the captions (~10 s, from the saved `clip_XX.base.mp4`) and teaches the
  person the voice. **People talking** (`SPEAKERS_NUM`, 2–6) tells the speaker detection
  how many voices to look for. Saved voices can be renamed, recolored or forgotten under
  the captions settings. The speaker detection can split one person into two voices when
  they shout or whisper; name both on the card.
- `CAPTION_SPEAKERS`: `streamer` (default, only the streamer's voice), `all`
  (everyone), or `split` (streamer word-by-word at the seam, game dialogue as
  small subtitles at the top). Also a choice in the app. The streamer is recognised by the language
  of each sentence (`TRANSCRIBE_LANG` vs `GAME_LANG`) plus a voice-print saved per channel in
  `Desktop/Clipping/voices/` (made from the voice that recurs across a run's
  sections; delete the file to relearn). Needs `PYANNOTE_AUTH_TOKEN` and the
  accepted terms of `pyannote/speaker-diarization-community-1`. Misses happen: a
  short shouted English line of his can land with the game, and a male game
  voice close to his can land with him.
- `LAYOUT`: the clips' format, also **Format** in the app (see **Clip formats**): `split` (default),
  `split-top`, `blur`, `center`, `landscape`, `square`, `track`.
- `FACECAM_BOX`: `auto` (finds the camera in each clip: the face that stays in
  one spot) or a fixed `x,y,w,h` on a 1920x1080 frame. Streamers move their camera
  between streams and even within one (e.g. a bigger cam during the intro).
- `TRANSCRIBE_ENGINE`: which model transcribes, also a choice in the app (see
  **Transcription models**). `whisper` (default) or `cohere`.
- `WHISPER_MODEL=auto`: `large-v3` on an NVIDIA GPU, `small` on CPU (on a Mac,
  set `large-v3-turbo` for usable non-English captions).
- `VIDEO_ENCODER=auto`: NVENC on NVIDIA, else libx264.
- `CLIPPING_DIR`: where the library goes (default: your Desktop/Clipping; on
  Windows the real Desktop is found even when OneDrive has moved it).
- `OLLAMA_MODEL`: the local model for titles and moment scoring (default `gemma4:12b`).
- `TRANSLATE_MODEL`: optional model for caption translation only. Blank uses `OLLAMA_MODEL`
  (normally `gemma4:12b`). Set a larger installed Ollama model here or in the app's
  **Translation model** field if you prefer it for a particular clipping job.
- `TELEGRAM_BUTTONS`: `1` (default) adds Posted / +1 day / Skip buttons to every clip the
  bot sends; `0` turns them off. See **Telegram buttons**.
- `YOUTUBE_API_KEY`: optional, for public YouTube view counts under **Performance**.

## App

**Windows:** double-click **`Start Clipping Studio.bat`** (or the "Clipping Studio"
shortcut on the Desktop). It starts the Clipping app and opens it in your browser; if an
older copy is still running it restarts it with the current code. Keep its window open
while you work; closing it stops the app.

On a Mac, double-click **`Clipping App.command`**, or run `python -m pipeline.app` anywhere.
The page is only reachable from this computer (127.0.0.1:8765).

The app has four tabs: **Clip a video**, **Find clips**, **Send clips** and **Performance**.

### Clip a video

Paste a YouTube link and press **Load**. The app uses **Pick times**: exact start-end
ranges, typed or marked with the timer button while the video plays. Each range becomes
one clip. Drag or use the arrows to arrange them: a joined video plays them in that
order ("Sort by time" puts them back in video order).

The sparkle button on a range lets the AI pick the best sentence-bounded part of it;
off means the range is clipped exactly. Type a title under a range to show it over the
clip's first 3 seconds (`TITLE_SECONDS`) and name the clip with it; **Suggest** writes
3 title options with Ollama from YouTube's captions. Each range shows whether it starts
and ends on a sentence break, with a **Snap** button to move it there.

The page also lists suggested moments in collapsible panels (they start collapsed).
Every row has **▶** to play just that part in the player and **Add** to add it as a range:

- **Recommended** (at the top, open): parts that two or more of the lists below agree
  on, with a 3/5-style count and the lists that found each one. A part is shown once, as
  its tightest version (captions first), so it starts and ends on sentences.
- **Top moments**: YouTube's "Most replayed" peaks. YouTube splits a video into 100
  replay blocks, so on long streams these are wide; they're added with the AI button on.
- **Moments from captions**: your local Ollama reads the video's YouTube captions in
  8-minute blocks and scores each moment on its hook, whether it's complete, and how much
  happens. Nothing is downloaded, so it works on fresh streams with no replay data.
  Saved per video in `work/_moments`.
- **Chat spikes**: downloads only the stream's chat replay and finds where chat
  exploded (laughs like wkwk/🤣 count double). Only streams with a chat replay.
  Saved in `work/_chat`.
- **Tagged in comments**: reads the top 600 comments and turns times viewers wrote
  ("7:10 nih buat klip 😂") into moments, ranked by likes. Saved in `work/_comments`;
  **Read again** later to catch new comments.
- **Clipped by others**: which parts of this video other clippers already made clips of,
  with their views (the same search as on the Find clips page, using the clippers you
  ticked there for this streamer).

**Format** chooses the clips' shape; see **Clip formats**. A small diagram next to it shows
where the gameplay, the facecam and the captions go.

**Transcription** chooses the model that writes the captions and picks the clip edges; see
**Transcription models**. A warning shows under it when the loaded video's language (or
`TRANSCRIBE_LANG` / `GAME_LANG`) isn't one the chosen model supports.

Tick **Give each clip an AI title (Ollama)** to have a title written for every clip from
its transcript while it's made; ranges with a title you typed keep yours.
`CLIP_TITLES=ollama` in `.env` ticks it by default. If Ollama isn't running, clips are made
without a title.

**Title style** offers headline, rounded lines, plain text, meme outline, marker swipe,
two-tone lines, breaking-news banner, comic bubble, and neon glow. The thumbnail shows
the selected look; **Customize** changes its font and background where applicable.
Titles appear at the start of the clip, wrap to at most three lines, and use the
layout's safe title area in vertical and landscape formats.

Tick **Also join the clips into one video** to get one more file of all the clips back to
back with a short fade between them (or straight cuts). The video's title is shown over
the first 3 seconds; edit or untick it.

While clipping, the progress card shows each step (download, voices, transcribe, render,
save, join). If one fails, **Retry from <step>** continues from there without redoing
the finished steps.

### Find clips

See **Finding other clippers' clips** below.

### Send clips

1. **Tick clips** from your library (newest week first; **Folders** filters by stream).
   **Best of the week** ticks up to 10 of the newest week's clips, most viewed first,
   and opens the Join form.
2. **Schedule and send**: choose one or more set profiles and check the posting
   calendar, then send. See **Telegram setup** and **Posting calendar** below.

The play button on a clip opens it with its post text, lets you correct the game, and
lets you pick a **cover**: three frames from the clip's loudest moments with its title on
them. With **Send a cover image with each clip** ticked, the bot sends the cover you
picked (else the frame where the streamer is loudest) with each clip.

**Join** makes one video from the ticked clips:
- **Vertical**: 1080x1920, like the clips.
- **YouTube compilation**: 1920x1080, each clip centred over a blurred copy of itself.
  YouTube chapters (one per clip, 10 s or longer, at least 3) are added to its
  description automatically, and the form previews them.

## Clip formats

| Format | Size | What it is | Good for |
|---|---|---|---|
| Vertical · gameplay on top, facecam below (`split`, default) | 1080x1920 | Gameplay crop above, the streamer's facecam below | Gaming Shorts, TikTok, Reels |
| Vertical · facecam on top (`split-top`) | 1080x1920 | The same, facecam first | Reaction-heavy moments |
| Vertical · blurred background (`blur`) | 1080x1920 | The whole frame, nothing cropped, over a blurred copy; title above, captions below | When the action fills the screen |
| Vertical · gameplay only (`center`) | 1080x1920 | A centre crop, no facecam | Streams without a cam |
| Landscape 16:9 (`landscape`) | 1920x1080 | The original frame with captions and title | Normal YouTube videos |
| Square 1:1 (`square`) | 1080x1080 | The whole frame over a blurred copy | Instagram or X feeds |
| Follow the speaker (`track`) | 1080x1920 | ClipsAI face tracking | Podcasts, IRL (needs `PYANNOTE_AUTH_TOKEN`) |

Captions and titles are placed for each format. The same moment can be made in several
formats: each one is its own clip, saved next to the others as `<time> - <title> (landscape).mp4`
(the default vertical one keeps the plain name). Covers take the clip's shape, so a
landscape clip gets a 16:9 thumbnail. "Also join the clips into one video" makes a 16:9
video from landscape clips; in **Send clips → Join**, use **YouTube compilation** for them.

## Transcription models

| | Whisper large-v3 (default) | Cohere Transcribe 2.0 |
|---|---|---|
| Languages | About 99, **Indonesian included** | Only 14: Arabic, Chinese (Mandarin), Dutch, English, French, German, Greek, Italian, Japanese, Korean, Polish, Portuguese, Spanish, Vietnamese. **No Indonesian** |
| Mixed-language streams | `TRANSCRIBE_PROMPT` and `GAME_LANG` keep each language as spoken | No prompt; it guesses the language per 30 s piece |
| Word times | WhisperX / Whisper | Its own alignment heads (10 ms) |
| Size | ~3 GB | 2B parameters, ~4 GB download the first time |

Cohere Transcribe is said to be more accurate on its 14 languages, but on an Indonesian
stream it is unusable: in a test on a Windah stream it turned Indonesian speech into
English translations, Japanese characters or made-up words, and skipped most of it.
Use it for videos in one of its languages; keep Whisper for Indonesian streams.

Each model's transcript is saved next to the section (`transcript.whisper.json`,
`transcript.cohere.json`), so switching back and forth doesn't transcribe again, and
clips made with the other model are made again with the chosen one. Cohere needs
`transformers` 5.27 or newer (in `requirements.txt`).

## Run (command line)

Always pass `--skip-publish`: without it, `pipeline.run` still tries the old Postiz
publish step, which this setup no longer uses.

Most-replayed moments only (fast; one clip per moment):

```bash
python -m pipeline.run "https://www.youtube.com/watch?v=VIDEO_ID" --peaks 3 --skip-publish
```

Exact time ranges you choose (one clip each, no AI pick):

```bash
python -m pipeline.run "https://www.youtube.com/watch?v=VIDEO_ID" --ranges 1:47:30-1:48:30,2:03:00-2:04:10 --skip-publish
```

Add `@` and a time to let the AI pick the best part of a range near that point
(`@` alone uses the middle): `--ranges 1:46:40-1:52:32@1:48:23`.
With `--combine`, `--join 1,3` puts only ranges 1 and 3 in the joined video.
`--clip-titles '["Hell nah, man!", ""]'` gives each range a title over its first 3 seconds
("" = none); the clip is named after it.

Set `TRANSCRIBE_ENGINE=cohere` in front of a command (or in `.env`) to transcribe with
Cohere Transcribe 2.0 instead of Whisper.

Whole video (best on the GPU machine):

```bash
python -m pipeline.run "https://www.youtube.com/watch?v=VIDEO_ID" --top 5 --skip-publish
```

Add `--combine` to any of these to also save `<date> <title> - all clips.mp4` next to
the clips: every clip in video order (with `--ranges`, in the order you list the
ranges), with any part where a clip overlaps the one before it played only once. Clips
cross-fade by default (`COMBINE_FADE_SECONDS`, 0.5); add `--transition cut` or set
`COMBINE_TRANSITION=cut` for straight cuts. The YouTube title shows over the first 3
seconds (`COMBINE_TITLE_SECONDS`); use `--title "your text"` to change it, or
`--no-title` / `COMBINE_TITLE=0` to leave it out. To join clips you already made:

```bash
python -m pipeline.combine work/VIDEO_ID            # or work/VIDEO_ID_peak1 work/VIDEO_ID_peak2 ...
```

Add `--layout horizontal` for a 16:9 YouTube compilation with chapters.

Re-export everything already processed to the Desktop library:

```bash
python -m pipeline.export --all
```

## Telegram setup

In **Send clips**, set up your destinations once (the setup folds away when it's done):

1. Under **Accounts**, add the names of your YouTube and TikTok accounts, with an
   optional handle or channel URL.
2. Under **Telegram bots**, register a private bot:
   1. Create a bot with [BotFather](https://t.me/BotFather), then open the bot's private
      chat and send `/start`.
   2. Choose the streamer's channel, paste the BotFather token, and click **Find my ID**.
      Choose your private chat (or paste its ID), then click **Save bot**.
   Tokens are encrypted for your Windows account in
   `%LOCALAPPDATA%\ClippingStudio\telegram_bots.json`; they are never put in the repo or
   the private website. Repeat for each streamer's bot.
3. Under **Set profiles**, create a profile such as “Windah Clipped”, tick one or more
   accounts, choose its Telegram bot, and click **Save profiles**.

When sending, tick the clips and select one or more set profiles. Each profile sends a
copy to its bot with posting text for its platforms: YouTube title, description and
tags, and/or a TikTok caption with hashtags. Oversized videos get a smaller copy for
Telegram's 50 MB bot upload limit. Save the video on your phone and paste the matching
fields into each platform. Clipping and joining never send anything by themselves.

Accounts and set profiles are saved in `Desktop/Clipping/accounts.json` (or Supabase
when configured). Retrying the same batch resumes it from `work/telegram-receipts`; if a
request times out after Telegram received it, check your chat before retrying.

### Bots in `.env` (advanced)

Instead of the panel, a bot can be set in `.env`. Save the token as
`TELEGRAM_BOT_TOKEN=...`, send `/start` to the bot, run
`.\.venv\Scripts\python.exe -m pipeline.telegram_delivery --chat-id` and save your
number as `TELEGRAM_CHAT_ID=...`. For a separate bot per streamer, use a suffix:

```dotenv
TELEGRAM_STREAMER_WINDAH=Windah Basudara
TELEGRAM_BOT_TOKEN_WINDAH=<bot token from BotFather>
TELEGRAM_CHAT_ID_WINDAH=<your private chat ID>
```

Find that chat ID with `... -m pipeline.telegram_delivery --chat-id WINDAH`. The source
channel name must match the one shown in **Send clips**. Keep tokens out of the README
and the website.

### Telegram buttons

Each clip the bot sends has a row of buttons per platform: **✅ Posted**, **⏰ +1 day**
and **❌ Skip**. Posted marks that platform done on the calendar (once every platform is
posted or skipped, the clip's status becomes `posted`); +1 day moves only that
platform's reminder a day later; Skip takes it off the calendar. Taps are picked up while
Clipping Studio is running (Telegram keeps them for 24 hours) and only from your own
bot chat. `TELEGRAM_BUTTONS=0` turns them off.

## Posting calendar

The calendar is in **Send clips**, next to the clip list on wide screens. It has week and
month views; use the arrows and Today to move around.

- **Plan this week** spreads the ticked clips over your **Posting slots** (the days and
  times you post, set once), skipping slots already taken. **Undo** puts it back.
- Suggested times use your saved views by posting hour once at least 8 clips have
  views (`BEST_TIMES_MIN_CLIPS`); before that, starter daytime and evening hours.
- Drag a reminder to another time, or open it to change its time or remove it. A clip
  that was already sent gets a short note from the bot about the new time.
- After a successful send, the reminders are saved in `posting_calendar.json` in your
  Clipping folder (or Supabase), and the bot sends a calendar file you can import into
  a calendar on your phone with notifications on.

These are reminders: you still upload to YouTube and TikTok yourself.

## Post text (descriptions and captions)

Each post's text is built per clip from two templates in your Clipping folder, created on
first use: **`youtube_description.txt`** (the YouTube description) and
**`tiktok_caption.txt`** (TikTok). Placeholders: `{title}`, `{handle}`
(the streamer's YouTube handle), `{channel}`, `{game}`, `{stream_url}` (the original stream
at the clip's moment) and `{hashtags}`; a line whose placeholder is empty is left out.

- The handle and the game are looked up once per video (yt-dlp, and your local Ollama model
  reading the stream's title) and cached in `work/_meta/<video id>.json`.
- Hashtags: `#<streamer> #<game> #<streamer><game>`, then the set profile's **brand
  hashtags** (e.g. `#windahclipped #klipmoment`), then `HASHTAGS` from `.env`; at most 12.

## Performance
- Under **Performance**, click the link icon beside a finished clip and paste its
  published YouTube or TikTok URL. With `YOUTUBE_API_KEY` set (a YouTube Data API v3
  key from Google Cloud), **Update stats** fetches public YouTube views, likes and
  comments. Automatic TikTok counts need TikTok API approval and aren't available yet.
- It shows your top clips and the average views by the hour you posted, which the
  posting calendar uses for its suggestions.

## Finding other clippers' clips
The **Find clips** tab shows what other channels clipped, finds the exact moments in the
original stream, and adds them to Pick times so you can make your own version:

- **Search clips**: type e.g. `Windah GTA` to see matching clips from any channel,
  most viewed first ("Only other channels" hides the streamers' own uploads).
- **Or follow clippers**: pick a streamer, press **Find clippers** (hashtag pages and
  searches), tick the real clip channels (or add one by `@handle`), then **Show their clips**.
- **Clips of a video**: paste a stream link to see every clip made from it and its most
  clipped moments (the same result appears in Pick times as **Clipped by others**).
  Paste a TikTok clip link to find its original YouTube stream.
- **Find source** on a clip: the videos linked in its description (or, if none, the
  streamer's streams from the 30 days before it) are compared word for word with the
  clip using YouTube's captions. You get the source stream and start–end of every
  moment; a compilation is split into its separate moments, even from different streams.
  Ranges get 2 s spare on each end; check them with ▶ in Pick times.
- **Titles**: the title written on their clip at each moment is read from a single
  frame by your local Ollama model (it must be able to see images, e.g. `gemma4:12b`),
  and used as the range's title, else their YouTube title. Edit any of them before clipping.
- **Add to Pick times** loads the source video and adds the ticked moments as separate
  ranges.

Nothing is downloaded to find a source, only captions, video details and single
frames; results are cached in `work/_discover`. Your streamers and clipper lists are
saved in `discover.json` in your Clipping folder. Settings: `DISCOVER_CANDIDATES`
(streams checked when a clip links none, default 8), `DISCOVER_READ_TITLES=0` to skip
reading titles, `OLLAMA_VISION_MODEL` to read them with another model.

## Age-restricted videos
YouTube only shows age-restricted videos to a signed-in adult account, so the app
needs your YouTube sign-in as a cookies file:

1. In Chrome, install the **Get cookies.txt LOCALLY** extension (it keeps the
   cookies on your PC).
2. Open a **new Incognito window** (allow the extension in Incognito), sign in to
   YouTube there, and open any video.
3. Click the extension, choose **youtube.com**, and **Export**.
4. Save the file as `youtube_cookies.txt` in the project folder, then **close the
   Incognito window** without signing out (signing out ends that session and
   the file stops working).

The app picks it up on the next Load. If age-restricted videos stop working
later, the session expired: export again. The file is your YouTube login, so
never share it (it's in `.gitignore`). A separate Google account just for
clipping is safest. Reading cookies straight from Chrome or Edge
(`YTDLP_COOKIES_FROM_BROWSER`) usually fails on Windows because they encrypt
and lock them; Firefox works.

## Private cloud companion and metadata migration

Clipping and Telegram delivery run on your PC. The Vercel site serves only
`public/` and `api/config.js`; it shows saved metadata after Supabase email
sign-in. MP4s, source downloads, the service-role key, and Telegram credentials
stay on the PC. The site uses a public Supabase anon key plus row-level security.

1. Create a Supabase project. In its SQL editor, run `supabase/schema.sql`.
   Enable email sign-in in Authentication. Add the site's final URL (including
   `https://klipmoment.fyi`) to Authentication → URL Configuration → Redirect URLs.
2. Create your auth user by signing in to the site once, or via the Supabase
   Authentication dashboard. Copy that user's UUID from Authentication → Users.
3. In Vercel, create a project from this repository with framework **Other** and
   output directory **public**. Add only `SUPABASE_URL` and
   `SUPABASE_ANON_KEY` as Vercel environment variables. Attach
   `klipmoment.fyi` to the project and follow Vercel's DNS instructions. Never
   add `SUPABASE_SERVICE_ROLE_KEY` to Vercel.
4. On this PC, add `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY`, and
   `SUPABASE_OWNER_ID` (the auth user UUID) to the untracked `.env`. Run
   `.\.venv\Scripts\python.exe -m pipeline.migrate_supabase` for a dry run,
   then repeat with `--apply`. It imports clip rows, saved edits, posting
   reminders, statistics, account and discovery settings, and existing
   analytics links. It stops if cloud records differ from local records; local
   files are retained as a backup. Restart Clipping Studio after successful
   verification. From then on, these records use Supabase and `clips.csv` is no
   longer written.

## Gotchas
- **ClipsAI is unmaintained** (last commit Jan 2024). `pipeline/compat.py`
  patches it at runtime for pyannote 4, multilingual clip finding and newer
  Whisper models; nothing in `.venv` is edited.
- Import warnings about torchcodec/FFmpeg versions and duplicate `AVF...` classes
  are harmless: the pipeline never uses torchcodec to read audio.
- "Most replayed" data only exists on videos with enough views, in ~100 slices
  (a 4-hour video's slices are ~2.4 minutes long).
- **Old Postiz code**: Postiz is no longer used. `pipeline/publish.py`, the Postiz
  settings in `.env.example` and the launcher's `START_POSTIZ=1` option are left over
  from it; don't set them up.
- **Rights**: only clip content you have permission to use (creator clipping
  programs, your own content, licensed material). Reposting others' videos gets
  channels struck or demonetized.
