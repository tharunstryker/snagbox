"""Shared pieces for the Google Drive and Mega downloaders."""
from __future__ import annotations

import re
import socket
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from yt_dlp.utils import DownloadError

from .core import BlockedError, LimitError, Limits, _Watch

MAX_FILES = 500
CHUNK = 1 << 16


@dataclass
class Item:
    name: str
    size: int = 0          # 0 = unknown
    folder: str = ""       # sub-folder inside the shared folder
    data: dict = field(default_factory=dict)


@dataclass
class Listing:
    source: str            # "drive" or "mega"
    title: str
    items: list
    is_folder: bool = False

    @property
    def size(self) -> int:
        return sum(i.size for i in self.items)


def clean_name(name: str, fallback: str = "file", limit: int = 180) -> str:
    """A name Android's shared storage accepts (no ? : * etc), with the extension kept."""
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", name or "").strip(" .") or fallback
    suffix = Path(name).suffix
    if len(suffix.encode()) > 20:
        suffix = ""
    stem = name[: len(name) - len(suffix)] if suffix else name
    while len((stem + suffix).encode()) > limit:
        stem = stem[:-1]
    return stem + suffix


def open_url(url: str, data: Optional[bytes] = None, headers: Optional[dict] = None, timeout: float = 20):
    req = urllib.request.Request(url, data=data, headers={"User-Agent": "Mozilla/5.0", **(headers or {})})
    try:
        return urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.HTTPError as e:
        if e.code == 429:
            raise BlockedError(str(e)) from None
        reason = {404: "not found", 403: "access denied", 509: "transfer quota reached, try later"}
        raise DownloadError(f"HTTP {e.code}: {reason.get(e.code, e.reason)}") from None
    except urllib.error.URLError as e:
        raise DownloadError(f"Couldn't connect: {e.reason}") from None


def stream(response, dest: Path, total: int, limits: Optional[Limits] = None,
           on_progress=None, cancel=None, transform=None) -> Path:
    """Write a response to dest (through a .part file), enforcing the limits."""
    limits = limits or Limits()
    if limits.max_size and total > limits.max_size:
        raise LimitError("size", f"{total / 1024**3:.1f} GB")
    watch = _Watch(limits, on_progress, cancel)
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    done = 0
    try:
        with open(part, "wb") as f:
            watch.hook({"status": "downloading", "downloaded_bytes": 0, "total_bytes": total})
            while True:
                chunk = response.read(CHUNK)
                if not chunk:
                    break
                done += len(chunk)
                f.write(transform(chunk) if transform else chunk)
                watch.hook({"status": "downloading", "downloaded_bytes": done, "total_bytes": total})
        if total and done != total:
            raise DownloadError("The download stopped early. Try again.")
        part.replace(dest)
        return dest
    except (socket.timeout, TimeoutError):
        raise LimitError("stall") from None
    finally:
        part.unlink(missing_ok=True)
