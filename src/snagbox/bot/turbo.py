"""Parallel upload for big files.

Pyrogram sends a file over one connection with a few chunks in flight. This sends the same
512 KB chunks over several media connections at once. Any failure falls back to Pyrogram's
own uploader, so a library change can only make it slower, not break uploads.

SNAGBOX_UPLOAD_CONNECTIONS  connections to use (default 4, max 8, 0 turns this off)
"""
from __future__ import annotations

import asyncio
import inspect
import logging
import os
import time

log = logging.getLogger("snagbox.turbo")
PART = 512 * 1024
BIG = 10 * 1024 * 1024      # Telegram's "big file" threshold
PER_CONNECTION = 4
TRIES = 5


def connections() -> int:
    try:
        return max(0, min(8, int(os.environ.get("SNAGBOX_UPLOAD_CONNECTIONS", 4))))
    except ValueError:
        return 4


async def parallel_upload(client, path: str, progress=None, progress_args=(), count: int = 4):
    from pyrogram import StopTransmission, raw
    from pyrogram.session import Session

    size = os.path.getsize(path)
    parts = (size + PART - 1) // PART
    file_id = client.rnd_id()
    dc_id = await client.storage.dc_id()
    auth_key = await client.storage.auth_key()
    test_mode = await client.storage.test_mode()
    sessions, tasks = [], []
    queue = iter(range(parts))
    done, wait_until = 0, 0.0
    fd = os.open(path, os.O_RDONLY)

    async def worker(session):
        nonlocal done, wait_until
        for index in queue:  # shared by all workers, so each part is taken once
            data = os.pread(fd, PART, index * PART)
            for attempt in range(1, TRIES + 1):
                await asyncio.sleep(max(0.0, wait_until - time.monotonic()))
                try:
                    ok = await session.invoke(raw.functions.upload.SaveBigFilePart(
                        file_id=file_id, file_part=index, file_total_parts=parts, bytes=data))
                    if not ok:
                        raise OSError("part refused")
                    break
                except StopTransmission:
                    raise
                except Exception as e:  # noqa: BLE001
                    if attempt == TRIES:
                        raise
                    flood = getattr(e, "value", None)  # FloodWait: everyone pauses
                    delay = flood if isinstance(flood, (int, float)) else attempt
                    wait_until = max(wait_until, time.monotonic() + delay)
            done += len(data)
            if progress:
                result = progress(done, size, *progress_args)
                if inspect.isawaitable(result):
                    await result

    try:
        for _ in range(count):
            session = Session(client, dc_id, auth_key, test_mode, is_media=True)
            sessions.append(session)
            await session.start()
        tasks = [asyncio.ensure_future(worker(s)) for s in sessions for _ in range(PER_CONNECTION)]
        await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for session in sessions:
            try:
                await session.stop()
            except Exception:  # noqa: BLE001 - never started, or already closed
                pass
        os.close(fd)
    return raw.types.InputFileBig(id=file_id, parts=parts, name=os.path.basename(path))


def install(client) -> None:
    """Route the client's big uploads through parallel_upload."""
    original = getattr(client, "save_file", None)
    if original is None:
        return

    async def save_file(path, file_id=None, file_part=0, progress=None, progress_args=()):
        count = connections()
        if (count and file_id is None and not file_part and isinstance(path, (str, os.PathLike))
                and os.path.getsize(path) > BIG):
            from pyrogram import StopTransmission

            started = time.monotonic()
            try:
                result = await parallel_upload(client, os.fspath(path), progress, progress_args, count)
                mb = os.path.getsize(path) / 1024**2
                log.info("turbo upload: %.0f MB at %.1f MB/s", mb, mb / max(time.monotonic() - started, 0.1))
                return result
            except StopTransmission:
                raise
            except Exception as e:  # noqa: BLE001
                log.warning("turbo upload failed, using the normal uploader: %r", e)
        return await original(path, file_id=file_id, file_part=file_part,
                              progress=progress, progress_args=progress_args)

    client.save_file = save_file
