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

from ..core import (
    BlockedError,
    GeoBlockedError,
    LimitError,
    NetworkError,
    download,
    fetch_file,
    fetch_gdrive,
    fmt_for_height,
    human_size,
    limit_message,
)
from .config import BotConfig
from .logic import Session, Throttle, cancel_rows, progress_text, quality_rows, video_caption

log = logging.getLogger("snagbox.bot")
VIDEO_EXT = {".mp4", ".mkv", ".webm", ".mov", ".m4v"}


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
    def __init__(self, cfg: BotConfig, stats: Stats):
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

    # ---- main entry
    async def run(self, io, sess: Session, key: str) -> None:
        cfg = self.cfg
        if self.pending >= cfg.max_queue:
            await io.edit("⏳ Too many jobs waiting. Try again in a minute.", quality_rows(sess.token, sess.info))
            return
        job = Job(sess.token)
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
        drive = direct and bool(info.get("drive"))
        height = int(key) if key.isdigit() else None
        label = "audio" if audio else "file" if direct else (f"{height}p" if height else "best quality")
        fmt = fmt_for_height(height) if height else "bv*+ba/b"

        def retry_rows():
            rows = quality_rows(tok, info, below=height, audio=False) if height else []
            return rows if len(rows) > 1 else None

        cfg.dir.mkdir(parents=True, exist_ok=True)
        est = (info.get("sizes") or {}).get(height) or 0
        free = shutil.disk_usage(cfg.dir).free
        if free < max(200 * 1024**2, int(est * 1.5)):
            await io.edit(f"💾 Not enough disk space ({human_size(free)} free). Pick a lower quality.",
                          retry_rows())
            return

        loop = asyncio.get_running_loop()
        dthr = Throttle(3)

        def on_prog(p: dict) -> None:  # worker thread
            if dthr.allow():
                asyncio.run_coroutine_threadsafe(
                    io.edit(progress_text("⬇️", "Downloading", label, p), cancel_rows(tok)), loop)

        await io.edit(progress_text("⬇️", "Downloading", label, {}), cancel_rows(tok))
        try:
            if drive:
                task = functools.partial(
                    fetch_gdrive, sess.url, jobdir, limits=cfg.limits, on_progress=on_prog,
                    cancel=job.cancel)
            elif direct:
                task = functools.partial(
                    fetch_file, sess.url, jobdir, limits=cfg.limits, on_progress=on_prog,
                    cancel=job.cancel)
            else:
                task = functools.partial(
                    download, sess.url, fmt, jobdir, limits=cfg.limits, on_progress=on_prog,
                    quiet=True, cancel=job.cancel, audio_only=audio)
            path = await asyncio.to_thread(task)
        except LimitError as e:
            if e.kind == "cancelled":
                await io.edit("⏹ Cancelled.")
                return
            self.stats.failed += 1
            await io.edit(limit_message(e), retry_rows())
            return
        except GeoBlockedError as e:
            self.stats.failed += 1
            await io.edit(limit_message(e))
            return
        except BlockedError as e:
            self.stats.failed += 1
            await io.edit(limit_message(e) + "\nYou can also send me a cookies.txt file here.")
            return
        except NetworkError as e:
            self.stats.failed += 1
            await io.edit(limit_message(e))
            return
        except DownloadError as e:
            self.stats.failed += 1
            text = short_error(e)
            if "format is not available" in text.lower():
                text = f"{label} isn't available for this link."
            await io.edit(f"✗ {text}\nTry another quality or link.", retry_rows())
            return

        if job.cancel.is_set():
            await io.edit("⏹ Cancelled.")
            return
        size = path.stat().st_size
        if size > cfg.max_upload:
            self.stats.failed += 1
            await io.edit(f"📦 Too big for Telegram ({human_size(size)}, limit {human_size(cfg.max_upload)}).\n"
                          "Pick a lower quality.", retry_rows())
            return

        meta = await asyncio.to_thread(media_info, path)
        meta.setdefault("duration", info.get("duration"))
        kind = "audio" if audio else ("video" if path.suffix.lower() in VIDEO_EXT else "document")
        title = path.name if drive else info.get("title") or "video"
        caption = video_caption({**info, "title": title}, label, human_size(size))
        name = safe_name(Path(title).stem if direct else title, path.suffix)

        await io.edit(progress_text("⬆️", "Uploading", label, {"done": 0, "total": size, "percent": 0}),
                      cancel_rows(tok))
        uthr = Throttle(3)

        def up_prog(cur: int, total: int) -> None:
            # Pyrogram calls this from a WORKER THREAD, so hand the edit to the loop thread-safely.
            if uthr.allow():
                p = {"done": cur, "total": total, "percent": (cur / total * 100) if total else None}
                asyncio.run_coroutine_threadsafe(
                    io.edit(progress_text("⬆️", "Uploading", label, p), cancel_rows(tok)), loop)

        # Watch Cancel from here too: a frozen upload never calls its progress callback.
        send = asyncio.ensure_future(
            io.send(path, kind, caption, name, meta, up_prog, job.cancel.is_set))
        deadline = loop.time() + cfg.upload_timeout
        try:
            while not send.done() and not job.cancel.is_set() and loop.time() < deadline:
                await asyncio.wait([send], timeout=0.5)
        finally:
            timed_out = not send.done() and not job.cancel.is_set()
            if not send.done():
                send.cancel()
                await asyncio.wait([send], timeout=5)
        if send.done() and not send.cancelled() and send.exception() and not job.cancel.is_set():
            raise send.exception()
        if timed_out:
            self.stats.failed += 1
            await io.edit("⏱ The upload took too long, so I cancelled it.\nTry a lower quality.", retry_rows())
            return
        if job.cancel.is_set():
            await io.edit("⏹ Cancelled.")
            return
        self.stats.ok += 1
        await io.close()
