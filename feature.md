# snagbox features

## Download sources

| Source | Terminal | Bot |
|---|---|---|
| Sites supported by yt-dlp (YouTube and many more) | `dl fm`, `dl get` | Send the link, pick a quality |
| Direct file links | `dl file URL` | Send the link |
| Google Drive public files and folders | `dl gd URL` | Send the link |
| Mega public files and folders | `dl mega URL` | Send the link |
| Unsupported pages (stream scan) | `dl sniff URL` | Send the link |
| Stream link plus its page | `dl sniff STREAM --referer PAGE` | `stream-link \| page-link` |
| Every link in a text file | `dl queue links.txt` | |

Folder links show the file count and total size before downloading.

## Stream finder

- Reads the page and its embedded players for stream links.
- With Playwright installed (Colab or PC), opens the page in a headless browser and presses play.
- Skips preview clips.
- Does not sign in, solve CAPTCHAs or handle DRM. Playlists are not supported yet.

## Bot

- Private: only the IDs in `OWNER_ID` can use it.
- Quality buttons with sizes where the site gives them.
- Progress for download and upload: speed, time left, file count and destination.
- Queue with cancel buttons (`/queue`, `/cancel`).
- Up to 10 links in one message, one quality for all.
- Choose which files to take from a Drive or Mega folder.
- Send a folder as one zip, or extract zip and tar archives before upload (`/settings`).
- Retry button, including "retry failed" for folders.
- Upload to your private chat or a channel, with a warning if the channel is lost.
- Thumbnails: automatic, your own picture, or off.
- Upload videos as video or as file.
- Screenshots after each video (1, 3, 5 or 10).
- Videos are repacked for streaming. Formats Telegram can't play are sent as files.
- Files over 2 GB are sent in parts.
- Parallel upload for files over 10 MB, falling back to the normal uploader. `SNAGBOX_UPLOAD_CONNECTIONS` sets the connections (default 4, 0 turns it off).
- Your own start GIF (`/setgif`), domain mirrors (`/mirrors`), restart message, `/stats`, `/proxy`, cookies.txt upload.

## Updates

- Warns when a new version is out. `/update` or `dl update` installs it.
- `SNAGBOX_AUTO_UPDATE=1` installs updates automatically.

## Limits (bot defaults)

60 minutes per download, 60 seconds with no data, 10 GB per file, 10 jobs in the queue.
