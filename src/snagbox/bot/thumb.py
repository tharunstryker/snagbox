"""Download a thumbnail so Telegram can show it as a photo (we send the bytes, not the URL)."""
from __future__ import annotations

import asyncio
import io
import shutil
import subprocess
import urllib.request
from typing import Optional

MAX_BYTES = 5 * 1024 * 1024


def _fetch(url: str) -> Optional[bytes]:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=10) as r:
        data = r.read(MAX_BYTES + 1)
    if not data or len(data) > MAX_BYTES:
        return None
    return data


def _to_jpeg(data: bytes) -> bytes:
    """Telegram photos want jpg/png. Convert anything else (webp...) with ffmpeg."""
    if data[:3] == b"\xff\xd8\xff" or data[:8] == b"\x89PNG\r\n\x1a\n":
        return data
    if not shutil.which("ffmpeg"):
        raise ValueError("not jpg/png and no ffmpeg")
    out = subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-i", "pipe:0", "-frames:v", "1", "-f", "mjpeg", "pipe:1"],
        input=data, capture_output=True, timeout=20)
    if out.returncode != 0 or not out.stdout:
        raise ValueError("ffmpeg could not convert thumbnail")
    return out.stdout


def _load(url: str) -> Optional[io.BytesIO]:
    try:
        data = _fetch(url)
        if not data:
            return None
        buf = io.BytesIO(_to_jpeg(data))
        buf.name = "thumb.jpg"
        return buf
    except Exception:  # noqa: BLE001 - a missing picture must never block the download
        return None


async def fetch_thumbnail(url: Optional[str]) -> Optional[io.BytesIO]:
    if not url or not url.startswith("http"):
        return None
    return await asyncio.to_thread(_load, url)
