# snagbox bot on Termux

## 1. Install

```bash
pkg install -y git clang
git clone https://github.com/tharunstryker/snagbox
cd snagbox
bash install-termux.sh
pip install pyrofork gdown TgCrypto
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
| `/start` | Welcome GIF and help |
| `/help` | Help text |
| `/id` | Your Telegram ID |
| `/stats` | Uptime, counts, free space, limits |
| `/cancel` | Stop the running job |
| `/proxy URL` or `/proxy off` | Set or clear a proxy |

Send a link to download it. Send `cookies.txt` if YouTube shows a bot check.

## Terminal commands

Run `dl help` to see them all.

## Update

```bash
cd ~/snagbox
git pull
pip install --force-reinstall --no-deps .
```
