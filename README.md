# Clipping pipeline: yt-dlp → ClipsAI → Postiz

```
YouTube URL
   │  yt-dlp  (pipeline/fetch.py)
   │    whole video, or --peaks N: only the N "Most replayed" moments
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
Desktop/Clipping/clips.csv      ← assign each clip to one of your accounts
   │  Postiz API (pipeline/publish.py --sheet)
   ▼
Drafts / scheduled posts on the right account's YouTube, TikTok and Instagram
```

Each stage can be re-run on its own and nothing is redone: downloads are tracked
in `work/downloaded.txt`, clips in each `manifest.json`, posts in `clips.csv`.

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
- `CAPTION_SPEAKERS`: `streamer` (default, only the streamer's voice), `all`
  (everyone), or `split` (streamer word-by-word at the seam, game dialogue as
  small subtitles at the top). Also a choice in the app. The streamer is recognised by the language
  of each sentence (`TRANSCRIBE_LANG` vs `GAME_LANG`) plus a voice-print saved per channel in
  `Desktop/Clipping/voices/` (made from the voice that recurs across a run's
  sections; delete the file to relearn). Needs `PYANNOTE_AUTH_TOKEN` and the
  accepted terms of `pyannote/speaker-diarization-community-1`. Misses happen: a
  short shouted English line of his can land with the game, and a male game
  voice close to his can land with him.
- `LAYOUT`: `split` for streams with a facecam, `track` for podcasts/interviews, `center`.
- `FACECAM_BOX`: `auto` (finds the camera in each clip: the face that stays in
  one spot) or a fixed `x,y,w,h` on a 1920x1080 frame. Streamers move their camera
  between streams and even within one (e.g. a bigger cam during the intro).
- `WHISPER_MODEL=auto`: `large-v3` on an NVIDIA GPU, `small` on CPU (on a Mac,
  set `large-v3-turbo` for usable non-English captions).
- `VIDEO_ENCODER=auto`: NVENC on NVIDIA, else libx264.
- `CLIPPING_DIR`: where the library goes (default: your Desktop/Clipping; on
  Windows the real Desktop is found even when OneDrive has moved it).
- `POSTIZ_API_KEY`: Postiz → Settings → Agents / Dev → API Key (older versions: Settings →
  Developers). Only needed for publishing. For a self-hosted Postiz (Docker, port 4007) also set
  `POSTIZ_URL=http://localhost:4007/api/public/v1`.

## App

**Windows, everything at once:** double-click **`Start Clipping Studio.bat`** (or the
"Clipping Studio" shortcut on the Desktop). It starts Docker Desktop (first clearing the
leftover socket files that can make Docker crash on start), then your self-hosted Postiz
(`docker compose up -d` in `%USERPROFILE%\postiz`, or `POSTIZ_DIR`), waits for it at
http://localhost:4007, and opens the Clipping app. Keep its window open while you work;
closing it stops the Clipping app, while Docker and Postiz run until you quit Docker Desktop.
Without Docker or Postiz it just opens the Clipping app.


Double-click **`Clipping App.bat`** (Windows) or **`Clipping App.command`** (Mac), or run
`python -m pipeline.app`. It opens a page in your browser where you paste a URL and choose:

- **Most replayed**: one clip from each of the top N moments
- **Pick times**: exact start–end ranges, typed or marked with the timer button while the
  video plays (each range is one clip as is). Drag or use the arrows to arrange them: the
  joined video plays them in that order ("Sort by time" puts them back in video order).
  The video's top "Most replayed" moments are listed there too; Add puts in a window
  centred on the peak and as wide as it (where replays stay above half the peak),
  between `MOMENT_MIN_SECONDS` (15) and `MOMENT_SECONDS` (60). YouTube splits every
  video into 100 replay blocks, so that is only precise on short videos. When a peak
  is wider than 60 s (long streams, where blocks are minutes long) the moment is added
  with the AI button on: the whole replayed section is downloaded and the AI picks
  the best sentence-bounded clip nearest the peak, like Most replayed. The button
  works on any range; off means the range is clipped exactly. When joining, the link
  button on each range chooses whether it goes in the joined video; every range is
  saved as its own clip either way. Type a title under a range to show it over that clip's first
  3 seconds (`TITLE_SECONDS`) and name the clip with it. **Suggest** fills in a title written by a free
  local model ([Ollama](https://ollama.com), `ollama pull gemma4:12b`) from what YouTube's
  captions say in that range; **Suggest titles** does every range without one. The play
  button plays a range from its start and stops at its end. Top moments can be collapsed
- **Whole video**: the N best segments of the full video

Tick **Give each clip an AI title (Ollama)** to have a free local model
([Ollama](https://ollama.com), `ollama pull gemma4:12b`) write a title for every clip from
its transcript while it's made, in any mode; it's shown over the clip's first 3 seconds and
names the file. Ranges with a title you typed keep yours. `CLIP_TITLES=ollama` in `.env`
ticks it by default. If Ollama isn't running, clips are made without a title.

Tick **Also join the clips into one video** to get one more file of all the
clips back to back, in the order they happen in the stream, with a short fade
between clips (or choose straight cuts next to the checkbox). The video's title is
shown over the first 3 seconds: it's filled in with the YouTube title when you
press Load, and you can edit it or untick it.

It shows each stage, a progress bar and the log, and plays the finished clips.
It never publishes; use `pipeline.publish` for that. The page is only reachable
from this computer (127.0.0.1:8765).

## Run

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

Whole video (best on the GPU machine):

```bash
python -m pipeline.run "https://www.youtube.com/watch?v=VIDEO_ID" --top 5 --skip-publish
```

Add `--combine` to any of these to also save `<date> <title> - all clips.mp4` next to
the clips: every clip in video order (with `--ranges`, in the order you list the
ranges), with any part where a clip overlaps the one before it played only once. Clips cross-fade by default (`COMBINE_FADE_SECONDS`, 0.5); add
`--transition cut` or set `COMBINE_TRANSITION=cut` for straight cuts. The YouTube
title shows over the first 3 seconds (`COMBINE_TITLE_SECONDS`); use
`--title "your text"` to change it, or `--no-title` / `COMBINE_TITLE=0` to leave it
out. To join clips you already made:

```bash
python -m pipeline.combine work/VIDEO_ID            # or work/VIDEO_ID_peak1 work/VIDEO_ID_peak2 ...
```

Re-export everything already processed to the Desktop library:

```bash
python -m pipeline.export --all
```

## Telegram setup for manual YouTube and TikTok uploads

In **Send clips**, set up your destinations once:

1. Under **Accounts**, add the names of your YouTube and TikTok accounts, with an optional handle or channel URL. These are saved account records for posting instructions; analytics sign-in is separate future work.
2. Under **Telegram bots**, register your private bot using its BotFather token and chat ID.
3. Under **Set profiles**, create a profile such as “Windah Clipped”, tick one or more accounts, choose its Telegram bot, and click **Save profiles**.
4. When sending clips, tick the clips and explicitly select one or more set profiles. Each selected profile sends a copy to its assigned bot, with posting text for the platforms in that profile. Clipping and joining no longer send automatically.

Open **Send clips → Telegram bots** in local Clipping Studio to register a bot once:

1. Create a bot with [BotFather](https://t.me/BotFather), then open the bot's private chat and send `/start`.
2. Choose the streamer's channel in the app, paste the BotFather token, and click **Find my chat ID**. Choose your private chat (or paste its ID), then click **Save bot**.
3. Assign the saved bot to a set profile. Repeat this short form once per additional bot. You can remove or replace a route from the same panel. Tokens are encrypted for your Windows account in `%LOCALAPPDATA%\ClippingStudio\telegram_bots.json`; they are not put in the repo or the private website. Reopen Clipping Studio if the panel says the server is too old.

Accounts and set profiles are saved in `Desktop/Clipping/accounts.json` (or Supabase when configured). Manual profile sends use the exact bot registered in the panel. Existing `.env` routes remain available to legacy command-line delivery.

The `.env` method below remains available for advanced setup:

1. Open [BotFather](https://t.me/BotFather) in Telegram, use `/newbot`, and follow its prompts. Save the token privately in the repository's `.env` as `TELEGRAM_BOT_TOKEN=...`.
2. Open your new bot's private chat and send `/start`. From PowerShell in this repository run `.\.venv\Scripts\python.exe -m pipeline.telegram_delivery --chat-id`. Match your own Telegram account in the output and save its number in `.env` as `TELEGRAM_CHAT_ID=...`.
3. Run **Start Clipping Studio.bat**. It starts the local clipping app. Choose set profiles in **Send clips** before sending. To start the legacy Postiz stack as well, set `START_POSTIZ=1` before launching.

Each MP4 comes with posting details for the platforms in the selected profile: YouTube title, description and tags and/or a TikTok caption with hashtags. Oversized videos get a smaller delivery copy for Telegram's 50 MB bot upload limit. Save the video on your phone and paste the matching fields into each platform.

### Add a separate bot for another streamer

1. In [BotFather](https://t.me/BotFather), create the bot. Open that bot's private chat and send `/start`.
2. In your private `.env`, add a route using a short uppercase suffix. The source channel name must match the one shown in **Send clips**:

```dotenv
TELEGRAM_STREAMER_WINDAH=Windah Basudara
TELEGRAM_BOT_TOKEN_WINDAH=<bot token from BotFather>
TELEGRAM_CHAT_ID_WINDAH=<your private chat ID>
```

3. To find the chat ID, save the token line first, then run `.\.venv\Scripts\python.exe -m pipeline.telegram_delivery --chat-id WINDAH` in PowerShell. Copy the number beside your Telegram name into `TELEGRAM_CHAT_ID_WINDAH`.
4. Reopen Clipping Studio. For the next streamer, use a new suffix in all three names (for example `MIAW`) and its exact source channel name. Each route sends that streamer's clips to its own bot chat.

The private website bot manager is planned. Keep bot tokens in the local encrypted registry or `.env`; do not put them in the README or the website.
For existing files, use **Send clips** and tick clips in posting order. The posting calendar is at the bottom of the page and starts expanded; collapse it when you want more room. It opens in a weekly view with one-hour rows and a column for each day. Use Week/Month, the arrows, and Today to navigate. After a Telegram delivery succeeds, the reminder dates are saved in `posting_calendar.json` in your Clipping folder and remain on the calendar after reopening the app, including when no clips are selected. Choose **Videos per day** (1–6) and edit any new clip's date or time before sending. New suggestions avoid days already filled by saved reminders. They use your saved historical view counts by posting hour when enough data exists; otherwise they use starter daytime and evening hours. These are suggestions, not guaranteed best times. Sending delivers the videos and their posting details immediately, plus a calendar file with the reviewed reminders. Import it into a calendar that syncs to your phone and enable event notifications; you still upload to YouTube and TikTok manually. The app records confirmed deliveries in `work/telegram-receipts` so retrying the same batch resumes it. If a request times out after Telegram receives it, check your chat before retrying.

## Legacy Postiz workflow

The **Send clips** page uses Telegram only. The older Postiz command-line workflow
remains in `pipeline.publish` for existing installations; it is not needed for manual
YouTube and TikTok uploads.

## TikTok with a self-hosted Postiz

TikTok only works when Postiz is reachable on a public HTTPS domain you own (it fetches
the videos from Postiz and only accepts https redirect addresses). The setup used here:

- A cheap domain on Cloudflare (e.g. `klipmoment.fyi`), with a Cloudflare Tunnel
  (`cloudflared tunnel create postiz`, config in `%USERPROFILE%\.cloudflared\config.yml`)
  sending `postiz.<domain>` to `http://localhost:4007`. **Start Clipping Studio.bat** starts
  the tunnel. In Postiz's `docker-compose.yaml`, `MAIN_URL` / `FRONTEND_URL` are
  `https://postiz.<domain>`, `NEXT_PUBLIC_BACKEND_URL` is that plus `/api`, and
  `DISABLE_REGISTRATION: 'true'` (it's public now). Add
  `https://postiz.<domain>/integrations/social/youtube` to the Google OAuth client too.
- Terms and privacy pages at the domain's root (Cloudflare Pages), which TikTok requires.
- A TikTok developer app in **Sandbox** mode (no app review): Login Kit with redirect
  `https://postiz.<domain>/integrations/social/tiktok`, Content Posting API, the domain
  verified with a DNS TXT record, the scopes Postiz asks for (`user.info.basic`,
  `user.info.profile`, `user.info.stats`, `video.list`, `video.upload`, `video.publish`;
  a missing one gives TikTok's "scope" error), and your TikTok account as a Target user.
  The Sandbox's own client key/secret go in `TIKTOK_CLIENT_ID` / `TIKTOK_CLIENT_SECRET`.
- `TIKTOK_METHOD=UPLOAD` in `.env`: clips arrive as drafts in your TikTok inbox and you
  post them from the TikTok app with any privacy. That needs no TikTok audit; posting
  directly (`DIRECT_POST`) stays private until TikTok audits the app.

## Post text (descriptions and captions)

Each post's text is built per clip from two templates in your Clipping folder, created on
first use: **`youtube_description.txt`** (the YouTube description) and
**`tiktok_caption.txt`** (TikTok and Instagram). Placeholders: `{title}`, `{handle}`
(the streamer's YouTube handle), `{channel}`, `{game}`, `{stream_url}` (the original stream
at the clip's moment) and `{hashtags}`; a line whose placeholder is empty is left out.

- The handle and the game are looked up once per video (yt-dlp, and your local Ollama model
  reading the stream's title) and cached in `work/_meta/<video id>.json`. In the app's
  Send clips list, the play button opens the clip with its post text and lets you correct the
  game.
- Hashtags: `#<streamer> #<game> #<streamer><game>`, then the account set's **brand
  hashtags** (set them under Account sets, e.g. `#windahclipped #klipmoment`), then
  `HASHTAGS` from `.env`; at most 12.

## Managing several clipping accounts

1. In Postiz, connect every account's YouTube/TikTok/Instagram channels, then list their ids:
   ```bash
   python -m pipeline.publish --list-integrations
   ```
2. Edit `Desktop/Clipping/accounts.json` (created on first export): one entry per
   account with its Postiz integration ids, e.g.
   `{"GamingClips": {"postiz_integration_ids": ["id1", "id2", "id3"]}}`.
3. Open `Desktop/Clipping/clips.csv` in Excel or Numbers. For each clip, set
   **account** (several: `GamingClips;FunnyMoments`), adjust the **caption** if you
   like, or set **status** to `skip`. Save it as CSV and close it.
4. Publish (drafts first, so you can check them in Postiz):
   ```bash
   python -m pipeline.publish --sheet --mode draft
   ```
   Add `--account GamingClips` to publish one account only. Use `--mode schedule`
   with `--every-hours 6` to space posts out. Each row's status changes to
   `drafted` / `scheduled` / `posted`, so nothing is posted twice.

## Performance and suggested times
- **Performance** (separate tab): views, likes, comments and shares of every clip that's
  live, from YouTube/TikTok through Postiz, with your top clips and the average views
  by the hour you posted. Press **Update stats** (it also updates by itself when the
  numbers are over 3 hours old). Saved in `stats.json` in your Clipping folder. TikTok
  clips sent to your inbox are finished in the TikTok app, so Postiz may not see them.
- **Send clips** suggests a posting calendar using saved views by posting hour when
  at least 8 clips have views (`BEST_TIMES_MIN_CLIPS`). Otherwise it uses starter
  daytime/evening slots. Choose 1–6 videos per day and revise every slot before
  sending the clips and reminder calendar to Telegram. These suggestions do not
  automatically upload to either platform.
- **Title options**: Suggest in Pick times writes 3 titles (a curiosity hook, a funny
  or dramatic one, a straightforward one); click one to use it.

## Finding other clippers' clips
The app's **Find clips from other clippers** section shows what other channels clipped,
finds the exact moments in the original stream, and adds them to Pick times so you
can make your own version:

- **Search clips**: type e.g. `Windah GTA` to see matching clips from any channel,
  most viewed first ("Only other channels" hides the streamers' own uploads).
- **Or follow clippers**: pick a streamer, press **Find clippers** (hashtag pages and
  searches), tick the real clip channels (or add one by `@handle`), then **Show their clips**.
- **Find source** on a clip: the videos linked in its description (or, if none, the
  streamer's streams from the 30 days before it) are compared word for word with the
  clip using YouTube's captions. You get the source stream and start–end of every
  moment; a compilation is split into its separate moments, even from different streams.
  Ranges get 2 s spare on each end; check them with ▶ in Pick times.
- **Titles**: the title written on their clip at each moment is read from a single
  frame by your local Ollama model (it must be able to see images, e.g. `gemma4:12b`),
  and used as the range's title, else their YouTube title. Edit any of them before clipping.
- **Add to Pick times** loads the source video and adds the ticked moments as separate
  ranges. Clip them on their own; to join some later, tick them under Publish and
  use **Join into one video** (the result is saved next to the first clip and can be
  sent like any clip).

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

## Gotchas
- **ClipsAI is unmaintained** (last commit Jan 2024). `pipeline/compat.py`
  patches it at runtime for pyannote 4, multilingual clip finding and newer
  Whisper models; nothing in `.venv` is edited.
- Import warnings about torchcodec/FFmpeg versions and duplicate `AVF...` classes
  are harmless: the pipeline never uses torchcodec to read audio.
- "Most replayed" data only exists on videos with enough views, in ~100 slices
  (a 4-hour video's slices are ~2.4 minutes long).
- **TikTok**: until TikTok audits your Postiz app, direct posts can only be `SELF_ONLY`.
- **Self-hosted Postiz**: media must be reachable over public HTTPS for TikTok/Instagram,
  and you register your own developer app per platform.
- Postiz API is rate limited (~30–90 requests/hour); each clip is one `/posts` call
  covering all of its account's channels.
- **Rights**: only clip content you have permission to use (creator clipping
  programs, your own content, licensed material). Reposting others' videos gets
  channels struck or demonetized.

## Private cloud companion and metadata migration

Clipping and Telegram delivery still run on your PC. The Vercel site serves only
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
   analytics links. It stops if
   cloud records differ from local records; local files are retained as a
   backup. Restart Clipping Studio after successful verification. From then on,
   these records use Supabase and `clips.csv` is no longer written.

Under **Performance**, click the link icon beside a finished clip and paste its
published YouTube or TikTok video URL. Link data syncs to Supabase. For public
YouTube counts, create a YouTube Data API v3 key in Google Cloud, set
`YOUTUBE_API_KEY` in local `.env`, and press **Update stats**. TikTok links can
be recorded, but automatic TikTok counts require TikTok API approval and are
not yet available. Existing Postiz statistics remain accessible when the
YouTube key is absent; nothing in this setup publishes to Postiz.

For Telegram, create a private bot with `@BotFather`, send `/start` to it,
then follow the **Telegram setup** section above to set the bot token and chat
ID in local `.env`. No live clip is sent during setup.
