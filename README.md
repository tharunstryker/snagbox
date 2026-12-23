# snagbox

A phone-first downloader built on **yt-dlp**. One short command, no laptop needed.
Runs on **Termux**, **Linux/Mac/Windows** and **Google Colab** from the same code.

List the qualities once, then download any of them without pasting the link again.

## Install

**Termux** (Android):

```bash
pkg install -y git
git clone https://github.com/tharunstryker/snagbox
cd snagbox
bash install-termux.sh
```

**PC / Colab:**

```bash
pip install snagbox          # after it is published to PyPI
# or, from a clone:
pip install .
```

You also need **ffmpeg** to merge video and audio (`pkg install ffmpeg`, `apt install ffmpeg`, or `brew install ffmpeg`),
and for **YouTube** a JavaScript runtime: `pkg install nodejs` on Termux (or deno/node/bun elsewhere). `dl doctor` checks both.
Optional: `pip install "snagbox[gdrive]"` for Google Drive links.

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
| `dl gd URL [--folder]` | Google Drive file or folder |
| `dl queue links.txt [HEIGHT]` | Download every link in a file |
| `dl ls` / `dl rm` | List / delete finished files |
| `dl clean [-y]` | Delete leftover `.part` / `.ytdl` / `.aria2` files |
| `dl update` | Update yt-dlp (and gdown) |
| `dl doctor` | Check that everything works |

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
Send a link, tap a quality button, the file arrives in Telegram. Only the Telegram IDs in `OWNER_ID` can use it; everyone else is silently ignored.

1. Create a bot with **@BotFather** and copy the token.
2. Get `API_ID` and `API_HASH` from **my.telegram.org** (API development tools).
3. Open `notebooks/colab.ipynb` in Colab, add `BOT_TOKEN`, `API_ID`, `API_HASH`, `OWNER_ID` in the 🔑 Secrets panel, and run the cells.
   (Or anywhere else: `pip install "snagbox[bot]"`, set those four environment variables, run `dl bot`.)

**Setting values in Colab** (pick one):

- 🔑 **Secrets panel** (recommended): add each name and value, turn **Notebook access** on.
- **Type them in a cell** (nothing is saved): `os.environ["BOT_TOKEN"] = getpass.getpass("BOT_TOKEN: ")`. The notebook has a cell for this.
- Non-secret options (limits) can go straight in a cell: `os.environ["SNAGBOX_MAX_TOTAL"] = "10"`.

Do not type tokens as plain text in a cell: Colab saves cell text with the notebook, and shared notebooks expose it.

Bot commands: `/stats`, `/cancel`, `/id`. Send a `cookies.txt` file to the bot if YouTube shows a bot check.

**Safety limits** (so a stuck link can't freeze the bot): 10 min per download, 60 s with no data, 2 GB max, one job at a time. When one hits, the bot cancels, deletes the partial files and replies with a "try another link or a lower quality" message with buttons. Change them with `SNAGBOX_MAX_TOTAL`, `SNAGBOX_STALL`, `SNAGBOX_MAX_SIZE_MB`, `SNAGBOX_UPLOAD_TIMEOUT`.

Keep tokens in Colab Secrets or environment variables. Never commit them or paste them in a notebook cell.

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

## License

MIT
