"""Runs one download+upload job at a time. Knows nothing about Telegram:
it talks to a `JobIO` object (see app.py for the Pyrogram one, tests have a fake)."""
from __future__ import annotations

import asyncio
import functools
import json
import logging
import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from yt_dlp.utils import DownloadError

from .. import drive, mega
from ..core import (
    BlockedError,
    GeoBlockedError,
    LimitError,
    NetworkError,
    download,
    fetch_file,
    fmt_for_height,
    human_size,
    limit_message,
)
from .archive import extract, is_archive, make_zip
from .config import BotConfig
from .media import (VIDEO_EXT, make_streamable, make_thumb, part_count, probe_video, screenshots,
                    split_video, write_part)
from .settings import DEFAULTS
from .logic import (Session, Throttle, cancel_rows, fmt_duration, quality_rows, status_text,
                    video_caption)

log = logging.getLogger("snagbox.bot")


@dataclass
class Stats:
    ok: int = 0
    failed: int = 0
    ignored: int = 0
    started: float = field(default_factory=time.time)


class Job:
    def __init__(self, token: str):
        self.token = token
        self.cancel = threading.Event()
        self.title = ""


def media_info(path: Path) -> dict:
    """duration/width/height via ffprobe (best effort)."""
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=width,height:format=duration", "-of", "json", str(path)],
            capture_output=True, text=True, timeout=20,
        )
        d = json.loads(out.stdout or "{}")
        st = (d.get("streams") or [{}])[0]
        dur = (d.get("format") or {}).get("duration")
        return {"duration": int(float(dur)) if dur else None,
                "width": st.get("width"), "height": st.get("height")}
    except Exception:  # noqa: BLE001
        return {}


def safe_name(title: str, ext: str) -> str:
    base = re.sub(r"[\\/:*?\"<>|\x00-\x1f]", "", title).strip()[:80] or "video"
    return base + ext


def short_error(e: Exception) -> str:
    msg = (str(e).splitlines() or [type(e).__name__])[0]
    msg = re.sub(r"^ERROR:\s*", "", msg)
    msg = re.sub(r"^\[[^\]]+\]\s*[\w-]*:?\s*", "", msg)
    return msg[:200]


class JobRunner:
    def __init__(self, cfg: BotConfig, stats: Stats, settings=None):
        self.settings = settings
        self.cfg = cfg
        self.stats = stats
        self.current: Optional[Job] = None
        self.jobs: dict = {}
        self.pending = 0
        self._lock: Optional[asyncio.Lock] = None

    def _get_lock(self) -> asyncio.Lock:
        if self._lock is None:
            self._lock = asyncio.Lock()
        return self._lock

    # ---- controls
    def is_active(self, token: str) -> bool:
        return token in self.jobs

    def cancel_token(self, token: str) -> bool:
        j = self.jobs.get(token)
        if j:
            j.cancel.set()
        return bool(j)

    def cancel_current(self) -> bool:
        if self.current:
            self.current.cancel.set()
            return True
        return False

    def queue(self) -> list:
        """[(token, title, running)] in the order they will run."""
        return [(t, j.title, j is self.current) for t, j in self.jobs.items()]

    # ---- main entry
    async def run(self, io, sess: Session, key: str) -> None:
        cfg = self.cfg
        if self.pending >= cfg.max_queue:
            await io.edit("⏳ Too many jobs waiting. Try again in a minute.", quality_rows(sess.token, sess.info))
            return
        job = Job(sess.token)
        job.title = str(sess.info.get("title") or sess.url)
        self.jobs[sess.token] = job
        self.pending += 1
        jobdir = cfg.dir / sess.token
        try:
            if self.current:
                await io.edit("⏳ Queued, another download is running…", cancel_rows(sess.token))
            async with self._get_lock():
                if job.cancel.is_set():
                    await io.edit("⏹ Cancelled.")
                    return
                self.current = job
                try:
                    await self._work(io, sess, key, job, jobdir)
                finally:
                    self.current = None
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            log.exception("job crashed")
            self.stats.failed += 1
            await io.edit(f"✗ Something went wrong: {short_error(e)}")
        finally:
            self.pending -= 1
            self.jobs.pop(sess.token, None)
            shutil.rmtree(jobdir, ignore_errors=True)

    # ---- the actual work
    async def _work(self, io, sess: Session, key: str, job: Job, jobdir: Path) -> None:
        cfg, tok, info = self.cfg, sess.token, sess.info
        audio = key == "audio"
        direct = key == "file"
        listing = info.get("listing") if direct else None
        height = int(key) if key.isdigit() else None
        label = "audio" if audio else "file" if direct else (f"{height}p" if height else "best quality")
        fmt = fmt_for_height(height) if height else "bv*+ba/b"
        opts = self.settings.get(sess.chat_id) if self.settings else dict(DEFAULTS)
        where = opts["channel_title"] if opts["channel"] else "PM"

        def retry_rows():
            rows = quality_rows(tok, info, below=height, audio=False) if height else []
            return rows if len(rows) > 1 else None

        cfg.dir.mkdir(parents=True, exist_ok=True)
        items = listing.items if listing else [None]
        count, all_bytes = len(items), listing.size if listing else 0
        loop = asyncio.get_running_loop()
        before, failures, failed_items = 0, [], []
        packing = bool(listing) and count > 1 and opts.get("zip")
        pack = jobdir / "pack"

        for number, item in enumerate(items, 1):
            if job.cancel.is_set():
                break
            folder = pack / item.folder if packing else jobdir / str(number)
            name = item.name if item else str(info.get("title") or "video")
            files = (number, count, before, all_bytes)
            est = item.size if item else (info.get("sizes") or {}).get(height) or 0
            need = max(200 * 1024**2, int(est + min(est, cfg.max_upload)))
            free = shutil.disk_usage(cfg.dir).free
            if free < need:
                problem = f"💾 Not enough disk space ({human_size(free)} free)."
            else:
                problem, path = await self._download(
                    io, sess, job, folder, item, name, files, fmt, audio, direct, where)
            if problem is None:
                before += path.stat().st_size
                if not packing:
                    problem = await self._handle(
                        io, sess, job, folder, path, name, files, label, audio, direct, opts, where)
            if not packing:
                shutil.rmtree(folder, ignore_errors=True)
            if job.cancel.is_set():
                break
            if problem:
                failures.append((name, problem))
                failed_items.append(item)

        if packing and not job.cancel.is_set() and len(failures) < count:
            await io.edit(f"🗜 Zipping {count - len(failures)} files…", cancel_rows(tok))
            if shutil.disk_usage(cfg.dir).free < before + 200 * 1024**2:
                failures.append(("zip", "💾 Not enough disk space to make the zip."))
            else:
                bundle = jobdir / "bundle"
                bundle.mkdir(exist_ok=True)
                name = safe_name(str(info.get("title") or "folder"), ".zip")
                path = await asyncio.to_thread(make_zip, pack, bundle / name, job.cancel)
                shutil.rmtree(pack, ignore_errors=True)
                if not job.cancel.is_set():
                    problem = await self._deliver(io, sess, job, bundle, path, name, (1, 1, 0, 0),
                                                  "zip", False, True, opts, where)
                    if problem:
                        failures.append((name, problem))

        if job.cancel.is_set():
            await io.edit("⏹ Cancelled.")
            return
        if failures:
            self.stats.failed += 1
            again = [("🔁 Retry", f"q:{tok}:{key}")]
            if count == 1:
                await io.edit(failures[0][1], (retry_rows() or []) + [again])
            else:
                lines = "\n".join(f"• {n[:50]}: {e.splitlines()[0][:90]}" for n, e in failures[:8])
                info["failed"] = failed_items
                rows = [[("🔁 Retry failed", f"r:{tok}")]] if failed_items else [again]
                await io.edit(f"⚠️ {count - len(failures)} of {count} files uploaded.\nFailed:\n{lines}", rows)
            return
        self.stats.ok += 1
        if count > 1:
            await io.edit(f"✅ Done: {count} files • {human_size(before)}\n📤 To: {where}")
        else:
            await io.close()

    async def _handle(self, io, sess, job, folder, path, name, files, label, audio, direct, opts, where):
        """Deliver a download, unpacking it first if that setting is on."""
        if not (opts.get("unzip") and is_archive(path)):
            return await self._deliver(io, sess, job, folder, path, name, files, label, audio, direct, opts, where)
        await io.edit(f"📂 Unpacking {name[:120]}…", cancel_rows(sess.token))
        outdir = folder / "unpacked"
        free = shutil.disk_usage(folder).free - 200 * 1024**2
        try:
            members = await asyncio.to_thread(extract, path, outdir, max(0, free), job.cancel)
        except Exception as e:  # noqa: BLE001 - password, damaged or too big: send it as it is
            log.warning("unpack failed: %s", e)
            await io.edit(f"ℹ️ Couldn't unpack it ({str(e)[:100]}). Sending the archive.", cancel_rows(sess.token))
            return await self._deliver(io, sess, job, folder, path, name, files, label, audio, direct, opts, where)
        path.unlink()
        for number, member in enumerate(members, 1):
            if job.cancel.is_set():
                return None
            problem = await self._deliver(
                io, sess, job, member.parent, member, member.name, (number, len(members), 0, 0),
                label, False, True, opts, where)
            member.unlink(missing_ok=True)
            if problem:
                return problem
        return None

    async def _download(self, io, sess, job, folder, item, name, files, fmt, audio, direct, where):
        """Returns (None, path) or (error text, None)."""
        cfg, tok = self.cfg, sess.token
        loop = asyncio.get_running_loop()
        throttle, started = Throttle(3), time.monotonic()
        listing = sess.info.get("listing")
        engine = {"drive": "Drive", "mega": "Mega"}[listing.source] if item else "direct" if direct else "yt-dlp"

        def text(p):
            return status_text("Downloading", name, p, time.monotonic() - started, where, files, engine)

        def on_prog(p: dict) -> None:  # worker thread
            if throttle.allow():
                asyncio.run_coroutine_threadsafe(io.edit(text(p), cancel_rows(tok)), loop)

        await io.edit(text({}), cancel_rows(tok))
        kw = dict(limits=cfg.limits, on_progress=on_prog, cancel=job.cancel)
        if item:
            module = drive if listing.source == "drive" else mega
            task = functools.partial(module.fetch, item, folder, **kw)
        elif direct:
            task = functools.partial(fetch_file, sess.url, folder, **kw)
        else:
            if sess.info.get("referer"):
                kw["referer"] = sess.info["referer"]
            task = functools.partial(download, sess.url, fmt, folder, quiet=True, audio_only=audio, **kw)
        try:
            return None, await asyncio.to_thread(task)
        except LimitError as e:
            return limit_message(e), None
        except BlockedError as e:
            extra = "" if isinstance(e, GeoBlockedError) else "\nYou can also send me a cookies.txt file here."
            return limit_message(e) + extra, None
        except NetworkError as e:
            return limit_message(e), None
        except DownloadError as e:
            msg = short_error(e)
            if "format is not available" in msg.lower():
                msg = "That quality isn't available for this link."
            return f"✗ {msg}\nTry another quality or link.", None
        except Exception as e:  # noqa: BLE001 - one bad file must not end a folder job
            log.warning("download failed: %s", e)
            return f"✗ {short_error(e)}", None

    async def _deliver(self, io, sess, job, folder, path, name, files, label, audio, direct, opts, where):
        """Upload one downloaded file (in parts if needed), then screenshots."""
        cfg = self.cfg
        size = path.stat().st_size
        ext = path.suffix.lower()
        is_video = not audio and ext in VIDEO_EXT
        meta = await asyncio.to_thread(media_info, path) if is_video or audio else {}
        meta.setdefault("duration", sess.info.get("duration"))
        # Make videos playable before uploading; what Telegram can't play goes as an intact file.
        playable = is_video and not opts["as_doc"]
        segments, note = None, ""
        probed = await asyncio.to_thread(probe_video, path) if is_video else None
        if probed:
            meta.update({k: probed[k] for k in ("width", "height", "duration") if probed[k]})
        if playable and probed:
            await io.edit(f"🛠 Preparing video for Telegram…\n📄 {name[:120]}", cancel_rows(sess.token))
            spare = shutil.disk_usage(folder).free > size + 200 * 1024**2
            fixed = await asyncio.to_thread(make_streamable, path, probed, job.cancel) if spare else None
            if job.cancel.is_set():
                return None
            if fixed:
                path.unlink()
                path, size, ext = fixed, fixed.stat().st_size, ".mp4"
            else:
                playable = False
                note = "\nℹ️ Sent as a file: Telegram can't play this format."
        if size > cfg.max_upload and playable and probed:
            if shutil.disk_usage(folder).free > size + 200 * 1024**2:
                segments = await asyncio.to_thread(split_video, path, probed, cfg.max_upload, job.cancel)
            if job.cancel.is_set():
                return None
        parts = len(segments) if segments else part_count(size, cfg.max_upload)

        thumb = None
        if opts["thumb"] == "custom" and self.settings:
            custom = self.settings.thumb_path(sess.chat_id)
            thumb = custom if custom.is_file() else None
        elif opts["thumb"] == "auto":
            thumb = await asyncio.to_thread(make_thumb, path, folder / "thumb.jpg", meta.get("duration"))
        meta["thumb"] = str(thumb) if thumb else None

        title = name if direct else str(sess.info.get("title") or "video")
        final = path.name if direct else safe_name(title, path.suffix)
        for index in range(parts):
            piece_meta = meta
            if segments:
                piece = segments[index]
                kind, upload_name = "video", piece.name
                part_info = await asyncio.to_thread(probe_video, piece) or {}
                part_thumb = thumb
                if opts["thumb"] == "auto":
                    part_thumb = await asyncio.to_thread(
                        make_thumb, piece, folder / "partthumb.jpg", part_info.get("duration"))
                piece_meta = {**meta, "duration": part_info.get("duration"),
                              "thumb": str(part_thumb) if part_thumb else None}
                caption = f"{title[:800]}\nPart {index + 1} of {parts} • {human_size(piece.stat().st_size)}"
            elif parts > 1:
                piece = await asyncio.to_thread(write_part, path, index, cfg.max_upload)
                kind, upload_name = "document", f"{final}.{index + 1:03d}"
                caption = (f"{title[:700]}\nPart {index + 1} of {parts} • {human_size(piece.stat().st_size)}\n"
                           f"Join in order: cat name.0* > name")
            else:
                piece, upload_name = path, final
                kind = "audio" if audio else "video" if playable else "document"
                caption = video_caption({**sess.info, "title": title}, label, human_size(size)) + note
            shown = upload_name if parts > 1 else name
            problem = await self._send(io, sess, job, piece, kind, caption, upload_name, piece_meta, shown, files, where)
            if parts > 1:
                piece.unlink(missing_ok=True)
            if problem or job.cancel.is_set():
                return problem

        if is_video and opts["shots"] and hasattr(io, "photo"):
            shots = await asyncio.to_thread(screenshots, path, folder, opts["shots"], meta.get("duration"))
            for shot, at in shots:
                if job.cancel.is_set():
                    break
                try:
                    await io.photo(shot, f"📸 {fmt_duration(at) if at >= 1 else '0:00'}  •  {title[:200]}")
                except Exception as e:  # noqa: BLE001 - the file itself is already delivered
                    log.warning("screenshot not sent: %s", e)
        return None

    async def _send(self, io, sess, job, path, kind, caption, name, meta, shown, files, where):
        cfg, tok = self.cfg, sess.token
        loop = asyncio.get_running_loop()
        throttle, started = Throttle(3), time.monotonic()
        size = path.stat().st_size

        def text(done):
            return status_text("Uploading", shown, {"done": done, "total": size},
                               time.monotonic() - started, where, files, "Telegram")

        def up_prog(cur: int, total: int) -> None:  # may run in a worker thread
            if throttle.allow():
                asyncio.run_coroutine_threadsafe(io.edit(text(cur), cancel_rows(tok)), loop)

        await io.edit(text(0), cancel_rows(tok))
        # Watch Cancel from here too: a frozen upload never calls its progress callback.
        send = asyncio.ensure_future(io.send(path, kind, caption, name, meta, up_prog, job.cancel.is_set))
        deadline = loop.time() + cfg.upload_timeout
        try:
            while not send.done() and not job.cancel.is_set() and loop.time() < deadline:
                await asyncio.wait([send], timeout=0.5)
        finally:
            timed_out = not send.done() and not job.cancel.is_set()
            if not send.done():
                send.cancel()
                await asyncio.wait([send], timeout=5)
        if job.cancel.is_set():
            return None
        if timed_out:
            return "⏱ The upload took too long, so I cancelled it."
        if not send.cancelled() and send.exception():
            log.warning("upload failed: %s", send.exception())
            return f"✗ Upload failed: {short_error(send.exception())}"
        return None
