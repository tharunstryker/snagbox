"""Telegram front-end (Pyrogram/MTProto, so files up to ~2 GB). Owner-only."""
from __future__ import annotations

import asyncio
import logging
import os
import shutil
import time
from pathlib import Path

from ..core import cookies_path, human_size
from .config import BotConfig, ConfigError, load_config
from .logic import SessionStore, card_text, extract_url, parse_cb, quality_rows
from .runner import JobRunner, Stats
from .thumb import fetch_thumbnail

log = logging.getLogger("snagbox.bot")

HELP = (
    "👋 Send me a link and I'll show quality buttons.\n\n"
    "/cancel – stop the running download\n"
    "/stats – status of this bot\n"
    "/id – show your Telegram ID\n\n"
    "If YouTube says \"bot check\", send me a cookies.txt file (only you can).\n"
    "Only download things you have the right to download."
)


def _markup(rows):
    from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup

    if not rows:
        return None
    return InlineKeyboardMarkup([[InlineKeyboardButton(t, callback_data=d) for t, d in row] for row in rows])


class PyroIO:
    """Adapter between the JobRunner and one Telegram status message."""

    def __init__(self, client, message):
        self.client, self.msg = client, message
        self._last_text = None

    async def edit(self, text, rows=None):
        from pyrogram.errors import MessageNotModified

        key = (text, repr(rows))
        if key == self._last_text:
            return
        self._last_text = key
        try:
            if getattr(self.msg, "photo", None):          # the thumbnail card is a photo message
                await self.msg.edit_caption(text[:1024], reply_markup=_markup(rows))
            else:
                await self.msg.edit_text(text, reply_markup=_markup(rows))
        except MessageNotModified:
            pass
        except Exception as e:  # noqa: BLE001 - never let a status update kill a job
            log.debug("edit failed: %s", e)

    async def send(self, path, kind, caption, name, meta, progress, should_stop):
        from pyrogram import StopTransmission

        def prog(cur, total):
            if should_stop():
                raise StopTransmission
            try:
                progress(cur, total)
            except Exception:  # noqa: BLE001 - a progress bar must never break an upload
                pass

        chat = self.msg.chat.id
        if kind == "video":
            await self.client.send_video(
                chat, str(path), caption=caption, file_name=name, supports_streaming=True,
                duration=meta.get("duration") or 0, width=meta.get("width") or 0,
                height=meta.get("height") or 0, progress=prog)
        elif kind == "audio":
            await self.client.send_audio(
                chat, str(path), caption=caption, file_name=name,
                duration=meta.get("duration") or 0, progress=prog)
        else:
            await self.client.send_document(chat, str(path), caption=caption, file_name=name, progress=prog)

    async def close(self):
        try:
            await self.msg.delete()
        except Exception:  # noqa: BLE001
            pass


def owner_filter(owners):
    """Only these Telegram user IDs pass (messages and button taps)."""
    from pyrogram import filters

    async def _is_owner(_, __, update):
        user = getattr(update, "from_user", None)
        return bool(user) and user.id in owners

    return filters.create(_is_owner, "owner")


def cleanup_leftovers(directory: Path) -> None:
    if directory.is_dir():
        for p in directory.iterdir():
            if p.is_dir():
                shutil.rmtree(p, ignore_errors=True)


def build_app(cfg: BotConfig):
    from pyrogram import Client, filters

    from ..core import probe

    from pyrogram.enums import ParseMode

    # DISABLED: titles with * _ < > must show as typed, not be read as formatting
    app = Client("snagbox", api_id=cfg.api_id, api_hash=cfg.api_hash, bot_token=cfg.token,
                 in_memory=True, parse_mode=ParseMode.DISABLED)
    stats = Stats()
    sessions = SessionStore()
    runner = JobRunner(cfg, stats)
    tasks: set = set()

    owner = owner_filter(cfg.owners)

    # ---- open to everyone: your own numeric ID (needed once, to set OWNER_ID)
    @app.on_message(filters.private & filters.command("id"))
    async def on_id(client, m):
        await m.reply_text(f"Your Telegram ID: {m.from_user.id}")

    # ---- everyone else is silently ignored
    @app.on_message(filters.private & ~owner & ~filters.command("id"), group=1)
    async def on_stranger(client, m):
        stats.ignored += 1

    @app.on_message(filters.private & owner & filters.command(["start", "help"]))
    async def on_start(client, m):
        await m.reply_text(HELP)

    @app.on_message(filters.private & owner & filters.command("cancel"))
    async def on_cancel(client, m):
        await m.reply_text("⏹ Cancelling…" if runner.cancel_current() else "Nothing is running.")

    @app.on_message(filters.private & owner & filters.command("stats"))
    async def on_stats(client, m):
        import yt_dlp

        cfg.dir.mkdir(parents=True, exist_ok=True)
        up = int(time.time() - stats.started)
        lim = cfg.limits
        await m.reply_text(
            f"🟢 Up {up // 3600}h {up % 3600 // 60}m\n"
            f"✅ {stats.ok} done • ✗ {stats.failed} failed • 🚫 {stats.ignored} ignored\n"
            f"💾 {human_size(shutil.disk_usage(cfg.dir).free)} free\n"
            f"⏱ limits: {int(lim.max_total // 60)} min total, {int(lim.stall)} s stall, "
            f"{human_size(lim.max_size)} max\n"
            f"🍪 cookies: {'yes' if cookies_path() else 'no'}\n"
            f"yt-dlp {yt_dlp.version.__version__}")

    @app.on_message(filters.private & owner & filters.document)
    async def on_cookies(client, m):
        doc = m.document
        if (doc.file_name or "").lower() != "cookies.txt":
            await m.reply_text("I only accept a file named cookies.txt.")
            return
        if (doc.file_size or 0) > 5 * 1024**2:
            await m.reply_text("That file is too big for a cookies.txt.")
            return
        cfg_dir = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "snagbox"
        cfg_dir.mkdir(parents=True, exist_ok=True)
        dest = cfg_dir / "cookies.txt"
        await m.download(file_name=str(dest))
        try:
            dest.chmod(0o600)
        except OSError:
            pass
        await m.reply_text("🍪 Cookies saved. Send the link again.")

    @app.on_message(filters.private & owner & filters.text & ~filters.regex(r"^/"))
    async def on_link(client, m):
        url = extract_url(m.text)
        if not url:
            await m.reply_text("Send me a link 🙂")
            return
        status = await m.reply_text("🔎 Checking link…")
        try:
            info = await asyncio.to_thread(probe, url)
        except Exception as e:  # noqa: BLE001
            from ..core import BlockedError, NetworkError, limit_message
            from .runner import short_error

            if isinstance(e, (BlockedError, NetworkError)):
                extra = "\nSend me a cookies.txt file to sign in." if isinstance(e, BlockedError) else ""
                await status.edit_text(limit_message(e) + extra)
            else:
                await status.edit_text(f"✗ {short_error(e)}")
            return
        if info.get("is_live"):
            await status.edit_text("📡 That's a live stream, which I can't download.")
            return
        sess = sessions.new(url, info, m.chat.id)
        markup = _markup(quality_rows(sess.token, info))
        photo = await fetch_thumbnail(info.get("thumbnail"))
        if photo:
            try:
                await m.reply_photo(photo, caption=card_text(info), reply_markup=markup)
                await status.delete()
                return
            except Exception as e:  # noqa: BLE001 - fall back to a text card
                log.debug("photo card failed: %s", e)
        await status.edit_text(card_text(info), reply_markup=markup)

    @app.on_callback_query(owner)
    async def on_choice(client, q):
        parsed = parse_cb(q.data)
        if not parsed:
            await q.answer()
            return
        token, key = parsed
        if key == "c":
            await q.answer("Cancelling…" if runner.cancel_token(token) else "Nothing to cancel.")
            return
        if key == "x":
            sessions.drop(token)
            await q.answer()
            try:
                await q.message.delete()
            except Exception:  # noqa: BLE001
                pass
            return
        sess = sessions.get(token)
        if not sess:
            await q.answer("That link expired. Send it again.", show_alert=True)
            return
        if runner.is_active(token):
            await q.answer("Already running.")
            return
        await q.answer("Starting…")
        t = asyncio.create_task(runner.run(PyroIO(client, q.message), sess, key))
        tasks.add(t)
        t.add_done_callback(tasks.discard)

    return app, stats, runner


async def run_forever(cfg: BotConfig = None) -> None:
    """Start the bot and keep it running. In a notebook: `await run_forever()`."""
    cfg = cfg or load_config()
    cfg.dir.mkdir(parents=True, exist_ok=True)
    cleanup_leftovers(cfg.dir)
    app, _, _ = build_app(cfg)
    await app.start()
    try:
        me = await app.get_me()
        log.info("Bot @%s is running. Owner IDs: %s", me.username, sorted(cfg.owners))
        print(f"✓ Bot @{me.username} is running. Send it a link. (Stop this cell to stop the bot.)")
        await asyncio.Event().wait()
    finally:
        await app.stop()


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("pyrogram").setLevel(logging.WARNING)
    try:
        asyncio.run(run_forever())
    except ConfigError as e:
        print(f"✗ {e}")
        return 2
    except KeyboardInterrupt:
        print("\n⏹ Bot stopped.")
    return 0
