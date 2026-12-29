"""Telegram front-end (Pyrogram/MTProto, so files up to ~2 GB). Owner-only."""
from __future__ import annotations

import asyncio
import logging
import os
import shutil
import signal
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

from .. import drive, mega, sniff, updates
from ..cloud import Listing
from ..core import mirrors, set_mirrors, is_colab, cookies_path, has_impersonate, human_size, proxy_url, redact_proxy
from .config import BotConfig, ConfigError, load_config
from .logic import SessionStore, card_text, direct_file_name, extract_url, listing_card, parse_cb, quality_rows, split_referer, extract_urls
from .media import make_thumb
from .settings import SHOT_CHOICES, Settings, menu
from .turbo import install as install_turbo
from .picker import apply as pick_apply, screen as pick_screen
from .runner import JobRunner, Stats, short_error
from .thumb import fetch_thumbnail

log = logging.getLogger("snagbox.bot")
COLAB_PROXY_WARNING = (
    "⚠️ You are running on Google Colab. Colab restricts connecting to remote proxies, and Google may "
    "end your session or restrict your account. You are responsible for that risk. "
    "Safer: run without a proxy, or use Termux or a PC."
)
MAX_LINKS = 10
def start_gif(folder: Path):
    """The GIF saved with /setgif, else SNAGBOX_START_GIF (a file path or https link), else None."""
    saved = folder / "start.mp4"
    if saved.is_file():
        return str(saved)
    value = os.environ.get("SNAGBOX_START_GIF", "").strip()
    if value.startswith(("http://", "https://")):
        return value
    path = Path(value).expanduser() if value else None
    return str(path) if path and path.is_file() else None


HELP = (
    "👋 Send me a link and I'll show quality buttons.\n\n"
    "/settings – destination, thumbnail, upload type, screenshots\n"
    "/queue – see and cancel waiting jobs\n"
    "/mirrors – swap a domain for a mirror\n"
    "/setgif – choose the /start GIF\n"
    "/update – install a new snagbox version\n"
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

    def __init__(self, client, message, target=None):
        self.client, self.msg = client, message
        self.target = target or message.chat.id   # where files go; status stays in the PM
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

        chat, thumb = self.target, meta.get("thumb")
        if kind == "video":
            await self.client.send_video(
                chat, str(path), caption=caption, file_name=name, supports_streaming=True, thumb=thumb,
                duration=meta.get("duration") or 0, width=meta.get("width") or 0,
                height=meta.get("height") or 0, progress=prog)
        elif kind == "audio":
            await self.client.send_audio(
                chat, str(path), caption=caption, file_name=name, thumb=thumb,
                duration=meta.get("duration") or 0, progress=prog)
        else:
            await self.client.send_document(
                chat, str(path), caption=caption, file_name=name, thumb=thumb,
                force_document=True, progress=prog)

    async def photo(self, path, caption):
        await self.client.send_photo(self.target, str(path), caption=caption)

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
    install_turbo(app)
    settings = Settings()
    runner = JobRunner(cfg, stats, settings)
    waiting: dict = {}          # user id -> "channel" or "thumb"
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
        gif = start_gif(settings.folder)
        if m.command[0] == "start" and gif:
            try:
                await client.send_animation(m.chat.id, gif, caption=HELP)
                return
            except Exception as e:  # noqa: BLE001 - fall back to plain text
                log.warning("start GIF not sent: %s", e)
        await m.reply_text(HELP)

    async def channel_problem(client, chat_id):
        """None if the bot can post in the channel, else a short reason."""
        from pyrogram.enums import ChatMemberStatus

        try:
            member = await client.get_chat_member(chat_id, "me")
        except Exception as e:  # noqa: BLE001
            log.debug("channel check failed: %s", e)
            return "I can't reach it. Was I removed?"
        if member.status == ChatMemberStatus.OWNER:
            return None
        if member.status != ChatMemberStatus.ADMINISTRATOR:
            return "I'm not an admin there."
        rights = member.privileges
        if rights and rights.can_post_messages is False:
            return "I don't have the 'Post messages' permission."
        return None

    def main_menu(user):
        return menu(settings.get(user), settings.thumb_path(user).is_file())

    async def dest_screen(client, user):
        s = settings.get(user)
        text = "📤 Upload destination\n\n"
        if not s["channel"]:
            text += "Now: your private chat."
        else:
            problem = await channel_problem(client, s["channel"])
            text += (f"⚠️ Channel lost: {s['channel_title']}\n{problem}\nAdd me again, or change the destination."
                     if problem else f"Now: channel “{s['channel_title']}” ✅")
        return text, [[("💬 My PM", "s:pm"), ("📢 Channel", "s:channel")], [("⬅️ Back", "s:main")]]

    @app.on_message(filters.private & owner & filters.command("setgif"))
    async def on_setgif(client, m):
        if (m.text or "").split()[1:] == ["off"]:
            waiting.pop(m.from_user.id, None)
            (settings.folder / "start.mp4").unlink(missing_ok=True)
            await m.reply_text("Saved start GIF removed.")
        else:
            waiting[m.from_user.id] = "gif"
            await m.reply_text("Send me the GIF for /start.")

    @app.on_message(filters.private & owner & filters.command("settings"))
    async def on_settings(client, m):
        waiting.pop(m.from_user.id, None)
        text, rows = main_menu(m.from_user.id)
        await m.reply_text(text, reply_markup=_markup(rows))

    @app.on_message(filters.private & owner & filters.command("queue"))
    async def on_queue(client, m):
        jobs = runner.queue()
        if not jobs:
            await m.reply_text("The queue is empty.")
            return
        lines = [f"{n}. {'▶️' if running else '⏳'} {title[:70]}" for n, (_, title, running) in enumerate(jobs, 1)]
        rows = [[(f"⏹ Cancel {n}", f"q:{token}:c")] for n, (token, _, _) in enumerate(jobs, 1)]
        await m.reply_text("🧾 Queue\n\n" + "\n".join(lines), reply_markup=_markup(rows))

    @app.on_callback_query(owner & filters.regex(r"^s:"))
    async def on_setting(client, q):
        user, action = q.from_user.id, q.data[2:]
        await q.answer()
        waiting.pop(user, None)
        back = [("⬅️ Back", "s:main")]
        if action == "close":
            await q.message.delete()
            return
        if action == "dest":
            text, rows = await dest_screen(client, user)
        elif action == "pm":
            settings.set(user, channel=None, channel_title="")
            text, rows = await dest_screen(client, user)
        elif action == "channel":
            waiting[user] = "channel"
            text = ("📢 1. Add me to your channel as an admin, with 'Post messages' on.\n"
                    "2. Then send me the channel ID (like -1001234567890), or forward the last "
                    "message from the channel with the forward tag.")
            rows = [[("⬅️ Back", "s:dest")]]
        elif action.startswith("thumb"):
            if action == "thumb:add":
                waiting[user] = "thumb"
                text, rows = "🖼 Send me the picture to use as thumbnail (as a photo).", [[("⬅️ Back", "s:thumb")]]
            else:
                if action.startswith("thumb:"):
                    mode = action.split(":")[1]
                    if mode == "remove":
                        settings.thumb_path(user).unlink(missing_ok=True)
                        mode = "auto"
                    settings.set(user, thumb=mode)
                now = settings.get(user)["thumb"]
                saved = settings.thumb_path(user).is_file()
                mark = lambda k, t: (("✅ " if now == k else "") + t, f"s:thumb:{k}")
                text = f"🖼 Thumbnail\n\nAutomatic takes a frame from the video.\nSaved picture: {'yes' if saved else 'no'}"
                rows = [[mark("auto", "Automatic"), mark("off", "Off")]]
                if saved:
                    rows.append([mark("custom", "My picture"), ("🗑 Remove it", "s:thumb:remove")])
                rows += [[("➕ Set my picture", "s:thumb:add")], back]
        elif action.startswith("shots"):
            if ":" in action:
                value = int(action.split(":")[1])
                if value in SHOT_CHOICES:
                    settings.set(user, shots=value)
            now = settings.get(user)["shots"]
            text = "📸 Screenshots sent after each video:"
            rows = [[(("✅ " if now == n else "") + (str(n) if n else "Off"), f"s:shots:{n}") for n in SHOT_CHOICES], back]
        else:
            if action in ("zip", "unzip"):
                settings.set(user, **{action: not settings.get(user)[action]})
            if action == "as":
                settings.set(user, as_doc=not settings.get(user)["as_doc"])
            text, rows = main_menu(user)
        try:
            await q.message.edit_text(text, reply_markup=_markup(rows))
        except Exception as e:  # noqa: BLE001 - "not modified" and the like
            log.debug("settings edit failed: %s", e)

    # Runs before the other handlers while /settings is waiting for a channel or picture.
    @app.on_message(filters.private & owner, group=-1)
    async def on_waiting(client, m):
        user = m.from_user.id
        want = waiting.get(user)
        if not want or (m.text or "").startswith("/"):
            return
        if want == "gif":
            if not (m.animation or m.video):
                await m.reply_text("Send a GIF, or /setgif off.")
            else:
                settings.folder.mkdir(parents=True, exist_ok=True)
                await m.download(file_name=str(settings.folder / "start.mp4"))
                waiting.pop(user, None)
                await m.reply_text("✅ Start GIF saved. Send /start to see it.")
        elif want == "thumb":
            is_image = m.photo or (m.document and (m.document.mime_type or "").startswith("image/"))
            if not is_image:
                await m.reply_text("Send a picture, or go back in /settings.")
            else:
                settings.folder.mkdir(parents=True, exist_ok=True)
                raw = settings.folder / f"thumb-{user}-raw.jpg"
                await m.download(file_name=str(raw))
                done = await asyncio.to_thread(make_thumb, raw, settings.thumb_path(user))
                raw.unlink(missing_ok=True)
                if done:
                    waiting.pop(user, None)
                    settings.set(user, thumb="custom")
                    text, rows = main_menu(user)
                    await m.reply_text("✅ Thumbnail saved.\n\n" + text, reply_markup=_markup(rows))
                else:
                    await m.reply_text("I couldn't convert that picture. Is ffmpeg installed?")
        else:
            chat = getattr(m, "forward_from_chat", None) or getattr(
                getattr(m, "forward_origin", None), "chat", None)
            raw = (m.text or "").strip()
            chat_id = chat.id if chat else int(raw) if raw.startswith("-100") and raw[1:].isdigit() else None
            if chat_id is None:
                await m.reply_text("Send the ID starting with -100, or forward a channel message.")
            else:
                problem = await channel_problem(client, chat_id)
                if problem:
                    await m.reply_text(f"⚠️ {problem}\nFix that, then send it again.")
                else:
                    info = await client.get_chat(chat_id)
                    waiting.pop(user, None)
                    settings.set(user, channel=chat_id, channel_title=info.title or str(chat_id))
                    text, rows = main_menu(user)
                    await m.reply_text("✅ Channel connected.\n\n" + text, reply_markup=_markup(rows))
        m.stop_propagation()

    @app.on_chat_member_updated()
    async def on_membership(client, update):
        chat = update.chat
        me = client.me.id if client.me else None
        member = update.new_chat_member or update.old_chat_member
        if not chat or not member or not member.user or member.user.id != me:
            return
        for user in cfg.owners:
            s = settings.get(user)
            if s["channel"] == chat.id and await channel_problem(client, chat.id):
                await client.send_message(user, f"⚠️ Channel lost: {s['channel_title']}. Check /settings.")

    @app.on_message(filters.private & owner & filters.command("update"))
    async def on_update(client, m):
        latest = await asyncio.to_thread(updates.newer_version, 0)
        if not latest:
            await m.reply_text("✅ No newer version found.")
        elif runner.pending:
            await m.reply_text("⏳ A job is running. Send /update again when it finishes.")
        else:
            await m.reply_text(f"⬇️ Installing snagbox {latest}…")
            if not await asyncio.to_thread(updates.install, latest):
                await m.reply_text("✗ Update failed. Check the terminal, or run: pip install -U snagbox")
            elif is_colab():
                await m.reply_text("✅ Installed. Restart the notebook to use it.")
            else:
                await m.reply_text("✅ Installed. Restarting…")
                app.restart_requested.set()

    def folder_rows(sess):
        rows = quality_rows(sess.token, sess.info)
        if sess.info["listing"].is_folder:
            rows.insert(1, [("📑 Choose files", f"p:{sess.token}:open")])
        return rows

    @app.on_callback_query(owner & filters.regex(r"^p:"))
    async def on_pick(client, q):
        _, token, action = q.data.split(":", 2)
        sess = sessions.get(token)
        if not sess or "listing" not in sess.info:
            await q.answer("That link expired. Send it again.", show_alert=True)
            return
        listing = sess.info["listing"]
        picked = sess.info.setdefault("picked", set())
        if action == "go":
            if not picked:
                await q.answer("Pick at least one file.", show_alert=True)
                return
            chosen = Listing(listing.source, listing.title, [listing.items[i] for i in sorted(picked)], True)
            new = sessions.new(sess.url, {"title": listing.title, "direct": True, "listing": chosen}, sess.chat_id)
            await q.answer()
            await q.message.edit_text(listing_card(chosen), reply_markup=_markup(folder_rows(new)))
            return
        page = pick_apply(action, picked, len(listing.items))
        text, rows = pick_screen(token, listing, picked, page)
        await q.answer()
        try:
            await q.message.edit_text(text, reply_markup=_markup(rows))
        except Exception as e:  # noqa: BLE001 - "not modified"
            log.debug("picker edit failed: %s", e)

    @app.on_callback_query(owner & filters.regex(r"^r:"))
    async def on_retry(client, q):
        sess = sessions.get(q.data[2:])
        failed = sess.info.get("failed") if sess else None
        if not failed:
            await q.answer("Nothing to retry. Send the link again.", show_alert=True)
            return
        old = sess.info["listing"]
        listing = Listing(old.source, old.title, list(failed), True)
        new = sessions.new(sess.url, {"title": old.title, "direct": True, "listing": listing}, sess.chat_id)
        channel = settings.get(q.from_user.id)["channel"]
        await q.answer("Retrying…")
        task = asyncio.create_task(runner.run(PyroIO(client, q.message, channel), new, "file"))
        tasks.add(task)
        task.add_done_callback(tasks.discard)

    async def prepare_link(url, chat_id, key):
        """(session, key) for one link of a batch, without asking anything."""
        source = drive if drive.parse(url) else mega if urlparse(url).hostname in ("mega.nz", "mega.co.nz") else None
        if source:
            listing = await asyncio.to_thread(source.resolve, url)
            return sessions.new(url, {"title": listing.title, "direct": True, "listing": listing}, chat_id), "file"
        name = direct_file_name(url)
        if name:
            return sessions.new(url, {"title": name, "direct": True}, chat_id), "file"
        try:
            return sessions.new(url, await asyncio.to_thread(probe, url), chat_id), key
        except Exception:
            title, streams = await asyncio.to_thread(sniff.find_streams, url)
            if not streams:
                raise
            return sessions.new(streams[0][0], {"title": title, "referer": streams[0][1]}, chat_id), key

    playlists: dict = {}
    batches: dict = {}          # batch token -> {"stop": bool, "current": token}

    async def run_batch(client, message, batch, key, channel):
        links, state = batch.info["links"], batches[batch.token]
        stop = [[("⏹ Stop all", f"q:{batch.token}:c")]]
        try:
            for number, url in enumerate(links, 1):
                if state["stop"]:
                    break
                await message.edit_text(f"🔗 Link {number} of {len(links)}", reply_markup=_markup(stop))
                status = await message.reply_text(f"🔎 Reading link {number}…")
                try:
                    sess, sess_key = await prepare_link(url, batch.chat_id, key)
                except Exception as e:  # noqa: BLE001 - go on with the next link
                    await status.edit_text(f"✗ Link {number}: {short_error(e)}")
                    continue
                if state["stop"]:
                    break
                state["current"] = sess.token
                await runner.run(PyroIO(client, status, channel), sess, sess_key)
            await message.edit_text("⏹ Stopped." if state["stop"] else f"🏁 Finished {len(links)} links.")
        finally:
            batches.pop(batch.token, None)

    async def offer_stream(m, stream, page, title, number=1):
        sess = sessions.new(stream, {"title": title, "referer": page}, m.chat.id)
        host = sniff.urlparse(stream).hostname or ""
        await m.reply_text(
            f"{number}. {sniff.kind(stream).upper()[:8]} • {host}",
            reply_markup=_markup([[("📥 Download", f"q:{sess.token}:best")], [("✖ Close", f"q:{sess.token}:x")]]))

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
            f"{'🌐 proxy: ' + redact_proxy(proxy_url()) + chr(10) if proxy_url() else ''}"
            f"🎭 impersonate: {'yes' if has_impersonate() else 'no (install curl-cffi)'}\n"
            f"yt-dlp {yt_dlp.version.__version__}")

    @app.on_message(filters.private & owner & filters.command("mirrors"))
    async def on_mirrors(client, m):
        value = (m.text or "").partition(" ")[2].strip().replace(" ", "")
        if not value:
            await m.reply_text(f"🔁 Mirrors: {mirrors() or 'none'}\nSet: /mirrors example.com=example.org\nClear: /mirrors off")
        elif value == "off":
            set_mirrors("")
            await m.reply_text(f"🔁 Saved mirrors cleared. Now: {mirrors() or 'none'}")
        elif all(len(p.split("=")) == 2 and all(p.split("=")) for p in value.split(",")):
            set_mirrors(value)
            await m.reply_text(f"🔁 Mirrors saved: {value}")
        else:
            await m.reply_text("Use: /mirrors example.com=example.org,site.com=site.net")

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
        if is_colab():
            val, _, answer = val.partition(" ")
            if answer.strip().lower() != "confirm":
                await m.reply_text(COLAB_PROXY_WARNING + "\n\nTo use it anyway, send: /proxy URL confirm")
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
            links = playlists.get(m.chat.id)
            text = (m.text or "").strip()
            if links and text[:1].isdigit():
                from ..playlist import parse_range
                try:
                    start, end = parse_range(text, len(links), MAX_LINKS)
                except ValueError:
                    await m.reply_text(f"Send a range like 1-5 (1-{len(links)}, max {MAX_LINKS})")
                    return
                chosen = [u for u in links[start - 1:end] if u]
                if not chosen:
                    await m.reply_text("Those videos are unavailable. Try another range.")
                    return
                playlists.pop(m.chat.id, None)
                sess = sessions.new(chosen[0], {"title": f"{len(chosen)} videos", "links": chosen}, m.chat.id)
                rows = [[(label, f"q:{sess.token}:{k}")] for label, k in
                        (("Best", "best"), ("720p", "720"), ("480p", "480"), ("Audio", "audio"), ("Close", "x"))]
                await m.reply_text(f"{len(chosen)} videos. Pick one quality:", reply_markup=_markup(rows))
                return
            await m.reply_text("Send me a link 🙂")
            return
        many = extract_urls(m.text)
        referer = split_referer(m.text)
        if len(many) > 1 and not referer:
            many = many[:MAX_LINKS]
            sess = sessions.new(many[0], {"title": f"{len(many)} links", "links": many}, m.chat.id)
            rows = [[("⭐ Best", f"q:{sess.token}:best"), ("720p", f"q:{sess.token}:720")],
                    [("480p", f"q:{sess.token}:480"), ("🎧 Audio", f"q:{sess.token}:audio")],
                    [("✖ Close", f"q:{sess.token}:x")]]
            await m.reply_text(f"🔗 {len(many)} links. Pick one quality for all of them:", reply_markup=_markup(rows))
            return
        if referer:
            await offer_stream(m, url, referer, sniff.urlparse(url).path.rsplit("/", 1)[-1] or "video")
            return
        source = drive if drive.parse(url) else mega if urlparse(url).hostname in ("mega.nz", "mega.co.nz") else None
        if source:
            status = await m.reply_text("🔎 Reading the link… folders can take a moment.")
            try:
                listing = await asyncio.to_thread(source.resolve, url)
            except Exception as e:  # noqa: BLE001
                await status.edit_text(f"✗ {short_error(e)}")
                return
            sess = sessions.new(url, {"title": listing.title, "direct": True, "listing": listing}, m.chat.id)
            await status.edit_text(listing_card(listing), reply_markup=_markup(folder_rows(sess)))
            return
        if "playlist" in url or "/sets/" in url:
            from ..core import ydl_base_opts
            from ..playlist import list_entries
            try:
                entries = await asyncio.to_thread(list_entries, url, ydl_base_opts(None, None))
            except Exception as e:  # noqa: BLE001
                await m.reply_text(f"Could not read the playlist: {short_error(e)}")
                return
            if entries:
                playlists[m.chat.id] = entries
                await m.reply_text(f"Playlist: {len(entries)} videos. Send a range like 1-5 (max {MAX_LINKS}).")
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

            if isinstance(e, (BlockedError, NetworkError)):
                extra = (
                    "\nSend me a cookies.txt file to sign in."
                    if isinstance(e, BlockedError) and not isinstance(e, GeoBlockedError)
                    else ""
                )
                await status.edit_text(limit_message(e) + extra)
            else:
                await status.edit_text("🕵️ Not a supported site. Scanning the page for video streams…")
                title, streams = await asyncio.to_thread(sniff.find_streams, url)
                if not streams:
                    await status.edit_text(
                        f"✗ {short_error(e)}\nI found no video stream in the page (preview clips are skipped). If a browser app shows "
                        "you the stream link, send: stream-link | page-link")
                else:
                    await status.edit_text(f"🎯 Found {len(streams)} stream(s) on: {title[:150]}")
                    for number, (stream, page) in enumerate(streams, 1):
                        await offer_stream(m, stream, page, title, number)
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
        if key == "c" and token in batches:
            batches[token]["stop"] = True
            runner.cancel_token(batches[token]["current"])
            await q.answer("Stopping…")
            return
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
        channel = settings.get(q.from_user.id)["channel"]
        if channel:
            problem = await channel_problem(client, channel)
            if problem:
                await q.answer(f"Channel lost. {problem} Check /settings.", show_alert=True)
                return
        await q.answer("Starting…")
        if sess.info.get("links"):
            if token in batches:
                return
            batches[token] = {"stop": False, "current": ""}
            job = run_batch(client, q.message, sess, key, channel)
        else:
            job = runner.run(PyroIO(client, q.message, channel), sess, key)
        t = asyncio.create_task(job)
        tasks.add(t)
        t.add_done_callback(tasks.discard)

    app.restart_requested = asyncio.Event()
    return app, stats, runner


async def watch_updates(app, cfg, runner) -> None:
    """Every 12 hours: warn the owners once per new version, or install it if auto-update is on."""
    told = None
    while True:
        latest = await asyncio.to_thread(updates.newer_version, 12 * 3600)
        if latest and updates.auto_update_enabled() and not is_colab():
            if not runner.pending and await asyncio.to_thread(updates.install, latest):
                app.restart_requested.set()
                return
        if latest and latest != told:
            told = latest
            for owner_id in cfg.owners:
                try:
                    await app.send_message(owner_id, updates.warning(latest) + "\nOr send /update")
                except Exception as e:  # noqa: BLE001
                    log.warning("update notice not sent: %s", e)
        await asyncio.sleep(3600)


async def run_forever(cfg: BotConfig = None) -> None:
    """Start the bot and keep it running. In a notebook: `await run_forever()`."""
    cfg = cfg or load_config()
    cfg.dir.mkdir(parents=True, exist_ok=True)
    cleanup_leftovers(cfg.dir)
    if is_colab() and proxy_url():
        print(COLAB_PROXY_WARNING)
    app, _, runner = build_app(cfg)
    restart, watcher = False, None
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
        watcher = asyncio.create_task(watch_updates(app, cfg, runner))
        await app.restart_requested.wait()
        restart = True
    except asyncio.CancelledError:
        print("\n⏹ Bot stopped.")
    finally:
        if watcher:
            watcher.cancel()
        if health:
            health.close()
        await app.stop()
    if restart:  # start again as a fresh process so the new code is loaded
        os.execv(sys.executable, [sys.executable, "-m", "snagbox.cli", "bot"])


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
