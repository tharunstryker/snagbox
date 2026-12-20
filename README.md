# termux-dl

A small **yt-dlp + aria2 + gdown wrapper for Termux**. One command, no Telegram bot, no laptop.

It doesn't reinvent downloading. It removes the typing: list the qualities once, then download any of them without pasting the link again.

## Install

```bash
pkg install -y git
git clone https://github.com/tharunstryker/termux-dl
cd termux-dl
bash install.sh
```

`install.sh` does everything: updates Termux packages (fixes the `libssl.so.4 not found` aria2 error), installs `python aria2 ffmpeg curl`, installs `yt-dlp` and `gdown` with pip, and puts `dl` in your PATH.

> Don't run `pip install --upgrade pip` in Termux. It is blocked on purpose and will error.

## Usage

```bash
dl fm "https://example.com/video"   # show the quality table, save the link
dl get 720                          # download up to 720p (no link needed)
dl id hls-2782                      # or pick an exact row from the table
```

| Command | What it does |
|---|---|
| `dl fm "URL"` | List formats and remember the link |
| `dl get <height> [URL]` | Best quality up to that height (480, 720, 1080...) |
| `dl id <ID> [URL]` | Download one exact format ID from the table |
| `dl file "URL"` | Direct file link with aria2 (resumable, 16 connections) |
| `dl gd "URL"` | Google Drive file (`dl gd --folder "URL"` for folders) |
| `dl queue links.txt [height]` | Download a list of links, one per line |
| `dl ls` | List downloaded files, newest first |
| `dl rm` | Pick files by number and delete (asks y/N) |
| `dl cancel` | Stop all running downloads |
| `dl clean [-y]` | Delete leftover `.part` / `.ytdl` / `.aria2` files |
| `dl update` | Update yt-dlp and gdown |
| `dl doctor` | Check that every tool is installed and working |

Files go to `~/storage/downloads` (your phone's Download folder). Change it with `DL_DIR=/path dl get 720`.

## Good to know

- **Format IDs are different for every site/link.** `hls-2782` only exists on the link where you saw it. Use `dl get 720` for a quality that works anywhere, and `dl id` only for an exact row.
- Some sites don't report video height. If `dl get` says "No format found", run `dl fm` and use `dl id`.
- **Ctrl+C** stops a download. Run the same command again to resume.
- A wake-lock is taken during downloads so Android doesn't kill Termux when the screen turns off. Also disable battery optimization for Termux.
- DRM-protected streams and login-gated content won't work.

## Uninstall

```bash
rm "$PREFIX/bin/dl"
```

## Legal

This tool only wraps yt-dlp, aria2 and gdown. Use it only for content you own, that is in the public domain, or that you otherwise have permission to download. You are responsible for what you download.

## License

MIT
