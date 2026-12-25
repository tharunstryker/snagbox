"""Telegram front-end (Pyrogram/MTProto, so files up to ~2 GB). Owner-only."""
from __future__ import annotations

import asyncio
import logging
import os
import shutil
import signal
import time
from pathlib import Path

from ..core import cookies_path, has_impersonate, human_size, proxy_url, redact_proxy
from .config import BotConfig, ConfigError, load_config
from .logic import SessionStore, card_text, direct_file_name, drive_link, extract_url, parse_cb, quality_rows
from .runner import JobRunner, Stats
from .thumb import fetch_thumbnail

log = logging.getLogger("snagbox.bot")
START_GIF = Path(__file__).with_name("start.mp4")

HELP = (
    "👋 Send me a link and I'll show quality buttons.\n\n"
    "/cancel – stop the running download\n"
    "/proxy – set or clear an HTTP/SOCKS5 proxy (fixes Colab geo-blocks)\n"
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


async def start_health_server(port: int):
    """Tiny 'ok' page. Web-service hosts (e.g. with $PORT set) require an open port."""
    async def handle(reader, writer):
        try:
            await asyncio.wait_for(reader.readline(), 5)
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\n"
                         b"Content-Length: 2\r\nConnection: close\r\n\r\nok")
            await writer.drain()
        except Exception:  # noqa: BLE001
            pass
        finally:
            writer.close()

    return await asyncio.start_server(handle, "0.0.0.0", port)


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
        if m.command[0] == "start":
            try:
                await client.send_animation(m.chat.id, str(START_GIF), caption=HELP)
                return
            except Exception as e:  # noqa: BLE001 - fall back to plain text
                log.warning("start GIF not sent: %s", e)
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
            f"🌐 proxy: {redact_proxy(proxy_url())}\n"
            f"🎭 impersonate: {'yes' if has_impersonate() else 'no (install curl-cffi)'}\n"
            f"yt-dlp {yt_dlp.version.__version__}")

    @app.on_message(filters.private & owner & filters.command("proxy"))
    async def on_proxy(client, m):
        parts = (m.text or "").split(None, 1)
        cfg_dir = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "snagbox"
        pf = cfg_dir / "proxy.txt"
        if len(parts) < 2 or not parts[1].strip():
            await m.reply_text(
                f"🌐 Proxy: {redact_proxy(proxy_url())}\n"
                "Set one: /proxy socks5://host:port  (or http://user:pass@host:port)\n"
                "Clear: /proxy off"
            )
            return
        val = parts[1].strip()
        if val.lower() in ("off", "clear", "none", "reset"):
            pf.unlink(missing_ok=True)
            os.environ.pop("SNAGBOX_PROXY", None)
            await m.reply_text("🌐 Proxy cleared.")
            return
        if "://" not in val:
            await m.reply_text("Include the scheme, e.g. socks5://host:port or http://host:port")
            return
        cfg_dir.mkdir(parents=True, exist_ok=True)
        pf.write_text(val + "\n", encoding="utf-8")
        try:
            pf.chmod(0o600)
        except OSError:
            pass
        await m.reply_text(f"🌐 Proxy saved: {redact_proxy(val)}")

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
        kind = drive_link(url)
        if kind == "folder":
            await m.reply_text("📁 Drive folders aren't supported in the bot yet. Send a single file link.")
            return
        if kind == "file":
            sess = sessions.new(url, {"title": "Google Drive file", "direct": True, "drive": True}, m.chat.id)
            await m.reply_text("📄 Google Drive file", reply_markup=_markup(quality_rows(sess.token, sess.info)))
            return
        filename = direct_file_name(url)
        if filename:
            sess = sessions.new(url, {"title": filename, "direct": True}, m.chat.id)
            await m.reply_text(f"📄 {filename[:200]}", reply_markup=_markup(quality_rows(sess.token, sess.info)))
            return
        status = await m.reply_text("🔎 Checking link…")
        try:
            info = await asyncio.to_thread(probe, url)
        except Exception as e:  # noqa: BLE001
            from ..core import BlockedError, GeoBlockedError, NetworkError, limit_message
            from .runner import short_error

            if isinstance(e, (BlockedError, NetworkError)):
                extra = (
                    "\nSend me a cookies.txt file to sign in."
                    if isinstance(e, BlockedError) and not isinstance(e, GeoBlockedError)
                    else ""
                )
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
            text = "Cancelling…" if runner.cancel_token(token) else "Nothing to cancel."
            try:
                await q.answer(text)
            except Exception as e:  # noqa: BLE001 - a late tap expires, the cancel still counts
                log.debug("answer failed: %s", e)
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
    health = None
    port = os.environ.get("PORT")
    if port:
        try:
            health = await start_health_server(int(port))
        except (OSError, ValueError) as e:
            log.warning("health server not started on PORT=%s: %s", port, e)
    await app.start()
    try:
        me = await app.get_me()
        log.info("Bot @%s is running. Owner IDs: %s", me.username, sorted(cfg.owners))
        print(f"✓ Bot @{me.username} is running. Send it a link. (Ctrl+C or stop the cell to quit.)")
        for owner_id in cfg.owners:
            try:
                await app.send_message(owner_id, "✅ Bot restarted")
            except Exception as e:  # noqa: BLE001 - e.g. owner never opened the chat
                log.warning("restart message not sent: %s", e)
        await asyncio.Event().wait()
    except asyncio.CancelledError:
        print("\n⏹ Bot stopped.")
    finally:
        if health:
            health.close()
        await app.stop()


async def _serve() -> None:
    """Script/server entry: also stop cleanly on SIGTERM (Docker, systemd, cloud hosts)."""
    try:
        asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, asyncio.current_task().cancel)
    except (NotImplementedError, RuntimeError):  # Windows
        pass
    await run_forever()


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("pyrogram").setLevel(logging.WARNING)
    try:
        asyncio.run(_serve())
    except ConfigError as e:
        print(f"✗ {e}")
        return 2
    except (KeyboardInterrupt, asyncio.CancelledError):  # includes SIGTERM while connecting
        print("\n⏹ Bot stopped.")
    return 0
