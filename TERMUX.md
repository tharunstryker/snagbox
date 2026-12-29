# snagbox bot on Termux

## 1. Install

```bash
pkg install -y python ffmpeg aria2 nodejs termux-tools clang python-cryptography
termux-setup-storage
pip install snagbox pyrofork TgCrypto
```

`TgCrypto` makes uploads much faster. Never run `pip install --upgrade pip` in Termux.

## 2. Get your values

- `BOT_TOKEN`: create a bot with @BotFather.
- `API_ID` and `API_HASH`: my.telegram.org, API development tools.
- `OWNER_ID`: your numeric Telegram ID. If you don't know it, put `1`, start the bot, send it `/id`, then edit the file.

## 3. Save them once

```bash
pkg install -y nano
nano ~/.snagbot.env
```

Add these lines, then save with Ctrl+O, Enter, Ctrl+X:

```bash
export BOT_TOKEN='your_token'
export API_ID='your_api_id'
export API_HASH='your_api_hash'
export OWNER_ID='your_user_id'
```

Then protect the file and create the start script:

```bash
chmod 600 ~/.snagbot.env
printf 'source ~/.snagbot.env\ntermux-wake-lock\nexec dl bot\n' > ~/snagbot
```

Never commit or share `~/.snagbot.env`.

## 4. Start and stop

```bash
bash ~/snagbot      # start
```

Press Ctrl+C to stop. Run the bot in only one place at a time.

## Bot commands

| Command | What it does |
|---|---|
| `/start` | Help, with your GIF if set |
| `/setgif` | Choose the start GIF (`/setgif off` removes it) |
| `/mirrors` | Set or clear domain mirrors |
| `/help` | Help text |
| `/id` | Your Telegram ID |
| `/stats` | Uptime, counts, free space, limits |
| `/settings` | Destination (PM or channel), thumbnail, video or file, screenshots |
| `/update` | Install a new version and restart |
| `/queue` | Waiting jobs, with cancel buttons |
| `/cancel` | Stop the running job |
| `/proxy URL` or `/proxy off` | Set or clear a proxy |

Send a link to download it. Drive and Mega folder links show the file count and size first. Files over 2 GB arrive in parts; join them with `cat name.0* > name`. Send `cookies.txt` if YouTube shows a bot check.

## Unsupported sites

The bot scans the page for video streams by itself. In the terminal use `dl sniff PAGE_URL`. If a browser app gives you a stream link, send the bot `stream-link | page-link`. It can't see links that only JavaScript creates, and it doesn't handle DRM.

## Terminal commands

Run `dl help` to see them all.

## Update

```bash
pip install -U snagbox
```

snagbox warns you when a new version is out. To install updates automatically, add `export SNAGBOX_AUTO_UPDATE=1` to `~/.snagbot.env`. To turn the check off, use `export SNAGBOX_NO_UPDATE_CHECK=1`.
