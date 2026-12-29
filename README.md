# snagbox

A phone-first downloader built on **yt-dlp**. One short command, no laptop needed.
Runs on **Termux**, **Linux/Mac/Windows** and **Google Colab** from the same code.

List the qualities once, then download any of them without pasting the link again.

**[Termux bot setup →](https://github.com/tharunstryker/snagbox/blob/main/TERMUX.md)**

## What it is

snagbox saves videos and files from links you give it. Use it from the terminal (`dl`) or through your own private Telegram bot, which sends the files to your chat or channel.

## Responsible use

- Download only what you own, have permission to save, or are allowed to by the licence and the site's terms.
- Don't use it to share copyrighted or private material without permission.
- It does not break DRM or sign in for you.
- You are responsible for what you download and upload.

## Network and privacy

- There is no built-in proxy. A proxy is used only if you set one (`--proxy`, `/proxy` or `SNAGBOX_PROXY`), or through your system's own proxy settings. The snagbox proxy settings may not cover Drive, Mega or the page scanner.
- snagbox has no analytics. It connects to the sites in your links (and what those pages load), Google Drive, Mega, Telegram and PyPI (update check; `SNAGBOX_NO_UPDATE_CHECK=1` turns it off).

## Features

- Download from yt-dlp sites, direct links, Google Drive and Mega (files and folders).
- Stream finder for unsupported pages, with an optional real browser.
- Private Telegram bot with channel upload, thumbnails, screenshots, queue and large-file splitting.
- Works on Termux, Linux, Mac, Windows and Colab.

**[See all features →](https://github.com/tharunstryker/snagbox/blob/main/feature.md)**

## Install

**Termux** (Android):

```bash
pkg install -y python ffmpeg aria2 nodejs termux-tools
termux-setup-storage
pip install snagbox
```

**PC / Colab:**

```bash
pip install snagbox
```

You also need **ffmpeg** to merge video and audio (`pkg install ffmpeg`, `apt install ffmpeg`, or `brew install ffmpeg`),
and for **YouTube** a JavaScript runtime: `pkg install nodejs` on Termux (or deno/node/bun elsewhere). `dl doctor` checks both.
Mega links need `cryptography` (Termux: `pkg install python-cryptography`).

> Termux tip: never run `pip install --upgrade pip` there. It is blocked on purpose.

## Use

```bash
dl fm "https://example.com/video"   # show the quality table, save the link
dl get 720                          # download up to 720p (no link needed)
dl id 136+140                       # or pick exact rows from the table
dl ls                               # list downloaded files
dl rm                               # pick files by number and delete
```

| Command | What it does |
|---|---|
| `dl fm URL` | List formats and remember the link |
| `dl get HEIGHT [URL]` | Best quality up to that height (480, 720, 1080...) |
| `dl id FORMAT [URL]` | Exact format ID(s) from the table, e.g. `136+140` |
| `dl file URL` | Direct file link (aria2 if installed, resumable) |
| `dl gd URL` | Public Google Drive file or folder |
| `dl mega URL` | Public Mega file or folder |
| `dl sniff PAGE_URL` | Find and download video on an unsupported page |
| `dl queue links.txt [HEIGHT]` | Download every link in a file |
| `dl ls` / `dl rm` | List / delete finished files |
| `dl clean [-y]` | Delete leftover `.part` / `.ytdl` / `.aria2` files |
| `dl update` | Update snagbox and yt-dlp |
| `dl doctor` | Check that everything works |
| `dl help` | Show all commands |
| `dl bot` | Run the Telegram bot |

Downloads go to `~/storage/downloads` on Termux, `/content/downloads` on Colab and `~/Downloads` elsewhere.
Change it with `--dir PATH` or the `SNAGBOX_DIR` environment variable.

### Optional limits

Stop a download that takes too long or hangs (handy on shared servers):

```bash
dl get 720 --max-time 10 --stall 60 --max-size 2000
```

`--max-time` is minutes, `--stall` is seconds without any data, `--max-size` is MB.
When a limit is hit the partial files are deleted. By default the CLI has no limits.

## Good to know

- **Format IDs differ per site and per link.** `136` on one link means nothing on another. Use `dl get 720` for something that works anywhere.
- **Video-only rows need audio:** `dl id 136+140`. Use only the first column of the table (`136`, not `812k`).
- **Codec:** by default you get H.264 + AAC in an `.mp4`, which plays on any phone. Add `--any-codec` for yt-dlp's own pick (often smaller AV1/VP9 `.webm`, but some phones can't play it).
- Press **Ctrl+C** to stop. Run the same command again to resume.
- On Termux a wake-lock is taken during downloads so Android does not kill the process.
- DRM-protected streams and login-gated content do not work.
- Some sites block cloud servers (Colab included). If you see "blocked", try another link or a different network.

## Telegram bot (private, owner-only)

Run snagbox as your own bot, e.g. on Google Colab (fast network, no phone storage used).
Send a link, tap a quality button, the file arrives in Telegram. Direct file links (`.zip`, `.apk`, `.pdf`, `.mp4` and so on) get a single **Download file** button, and so do public Google Drive and Mega links. Only the Telegram IDs in `OWNER_ID` can use it; everyone else is silently ignored.

1. Create a bot with **@BotFather** and copy the token.
2. Get `API_ID` and `API_HASH` from **my.telegram.org** (API development tools).
3. Open `notebooks/colab.ipynb` in Colab, add `BOT_TOKEN`, `API_ID`, `API_HASH`, `OWNER_ID` in the 🔑 Secrets panel, and run the cells.
   (Or anywhere else: `pip install "snagbox[bot]"`, set those four environment variables, run `dl bot`.)

**Setting values in Colab** (pick one):

- 🔑 **Secrets panel** (recommended): add each name and value, turn **Notebook access** on.
- **Type them in a cell** (nothing is saved): `os.environ["BOT_TOKEN"] = getpass.getpass("BOT_TOKEN: ")`. The notebook has a cell for this.
- Non-secret options (limits) can go straight in a cell: `os.environ["SNAGBOX_MAX_TOTAL"] = "10"`.

Do not type tokens as plain text in a cell: Colab saves cell text with the notebook, and shared notebooks expose it.

Bot commands: `/settings` (PM or channel, thumbnail, video or file, screenshots), `/queue`, `/cancel`, `/stats`, `/update`, `/id`. Send a `cookies.txt` file to the bot if YouTube shows a bot check.

**Safety limits:** 60 min per download, 60 s with no data, 10 GB per file, one job at a time with up to 10 in the queue. Files over 2 GB are sent in parts. Change the limits with `SNAGBOX_MAX_TOTAL`, `SNAGBOX_STALL`, `SNAGBOX_MAX_SIZE_MB`, `SNAGBOX_UPLOAD_TIMEOUT`.

snagbox warns you when a new version is out. Set `SNAGBOX_AUTO_UPDATE=1` to install updates automatically, or `SNAGBOX_NO_UPDATE_CHECK=1` to turn the check off.

Keep tokens in Colab Secrets or environment variables. Never commit them or paste them in a notebook cell.

## Where it runs, and what may not work

**Some sites do not work on Google Colab or other cloud servers**, even though the same link works on your phone or PC. Those servers are often in the US, where some sites are age-gated or region-blocked, and many sites also distrust data-center addresses. If that happens, run snagbox on **your PC, Termux, or a VPS in a region where the site is available**. A VPS or hosted platform is still a data-center address, so it can be blocked too.

| Where | CLI (`dl`) | Bot (`dl bot`) | Notes |
|---|---|---|---|
| PC (Windows, Mac, Linux) | yes | optional | No bot needed. Bot works only while the PC is on. |
| Termux | yes | yes | See [Termux setup](https://github.com/tharunstryker/snagbox/blob/main/TERMUX.md). |
| VPS | yes | yes | Best for an always-on bot. |
| Render / Heroku / Koyeb | no | yes | See below. |
| Colab | yes | yes | Temporary. Colab restricts web services unrelated to interactive computing and bans remote proxies, so use at your own risk. |

Run the bot in **one place at a time** for each bot token.

### PC, without the bot

Install Python 3.9+, ffmpeg, and Node 22+ or Deno (for YouTube), then:

```bash
pip install snagbox
dl get 720 "URL"
```

> **Not tested:** the VPS, Render, Heroku and Koyeb setups below have **not been built or deployed yet**. The Docker image has not been built either. Treat them as a starting point, and please report what fails.

### VPS (Docker)

```bash
cp .env.example .env      # fill in your values
docker build -t snagbox .
docker run -d --name snagbox --restart unless-stopped --env-file .env snagbox
docker logs -f snagbox
```

### Render

`render.yaml` deploys a Docker **web service**; add the four secrets in the dashboard. Free web services sleep after 15 minutes without incoming traffic, which stops the bot, have no persistent disk, and may be suspended for heavy outbound traffic. For an always-on bot use a paid plan or a VPS.

### Heroku

Heroku has no free tier. `heroku.yml` runs the bot as a worker:

```bash
heroku create
heroku stack:set container
heroku config:set BOT_TOKEN=... API_ID=... API_HASH=... OWNER_ID=...
git push heroku main
heroku ps:scale worker=1
```

### Koyeb

Not tested. Deploy from your GitHub repo as a **Web Service** using the **Dockerfile** builder, then:

1. Add `BOT_TOKEN`, `API_ID`, `API_HASH`, `OWNER_ID` as secrets.
2. Set `PORT=8000` and expose port `8000` (HTTP), so the health check finds the bot.
3. Run exactly one instance.

A free instance (where your account offers one) scales to zero after about an hour without incoming traffic, which stops the bot, and it has very little CPU and disk. Sign-up may need a card or a paid plan, so check Koyeb's current pricing.

On small instances set `SNAGBOX_MAX_SIZE_MB=500`. Check each host's acceptable-use rules before deploying.

## Troubleshooting

**"Sign in to confirm you're not a bot"** (YouTube):

1. Make sure `dl doctor` shows a JavaScript runtime and `yt-dlp-ejs` (without them YouTube extraction is degraded).
2. `dl update`, then try another network (Wi-Fi vs mobile data) or wait a few minutes. Shared mobile and cloud IPs get flagged often.
3. Still blocked? Pass cookies exported from a browser where you are signed in:
   `dl get 480 --cookies cookies.txt` (or save it as `~/.config/snagbox/cookies.txt`).
   Use a throwaway account, because YouTube can restrict accounts used this way. Never share or commit your cookies file.

**"Failed to resolve ... No address associated with hostname"**: no internet or DNS at that moment. Check your connection and retry.

## Develop

```bash
pip install -e .
python -m unittest -v        # local tests, no internet needed
```

`snagbox/core.py` has no printing or prompts, so front-ends can reuse it. The Telegram bot lives in `snagbox/bot/`: `logic.py` (parsing, buttons), `runner.py` (job queue, limits, cleanup) and `app.py` (the thin Pyrogram layer).

## Legal

snagbox only wraps yt-dlp. Use it for content you own, that is in the public domain, or that you have permission to download. You are responsible for what you download.

## Your own settings

| Variable | What it does | In the bot |
|---|---|---|
| `SNAGBOX_MIRRORS="example.com=example.org"` | Open links on a mirror domain; separate several with commas | `/mirrors` |
| `SNAGBOX_START_GIF="/path/or/https-link.gif"` | GIF sent with `/start` (none by default) | `/setgif` |

## License

Copyright © 2026 Kairo (tharunstryker)

[GNU AGPL v3.0 only](LICENSE). If you share a modified version, or let others use it over a network, you must offer them its source under the same license.

Versions released earlier under MIT remain available under MIT.
