"""Framework-free bot logic: parsing, sessions, button layout, text. Easy to test."""
from __future__ import annotations

import re
import secrets
import time
from dataclasses import dataclass, field
from typing import Optional
from urllib.parse import unquote, urlparse

from ..core import human_size

URL_RE = re.compile(r"https?://[^\s<>\"']+")
STANDARD_HEIGHTS = [2160, 1440, 1080, 720, 480, 360, 240, 144]
SESSION_TTL = 30 * 60


def extract_url(text: Optional[str]) -> Optional[str]:
    m = URL_RE.search(text or "")
    return m.group(0).rstrip(").,]>") if m else None


# Links ending in one of these are plain files: no yt-dlp, no quality picker.
FILE_EXT = frozenset(
    ".zip .rar .7z .tar .gz .xz .iso .apk .exe .msi .deb .pdf .epub .cbz .cbr "
    ".doc .docx .xlsx .pptx .txt .csv .jpg .jpeg .png .gif .webp "
    ".mp3 .m4a .flac .wav .mp4 .mkv .webm .mov .avi".split()
)


def direct_file_name(url: str) -> Optional[str]:
    """The file name if the link points straight at a file, else None."""
    name = unquote(urlparse(url).path).rsplit("/", 1)[-1].lstrip(".")
    dot = name.rfind(".")
    return name if dot > 0 and name[dot:].lower() in FILE_EXT else None


def drive_link(url: str) -> Optional[str]:
    """'file' or 'folder' for a Google Drive link, else None."""
    u = urlparse(url)
    if u.hostname not in ("drive.google.com", "drive.usercontent.google.com"):
        return None
    if "/folders/" in u.path:
        return "folder"
    return "file" if "/file/d/" in u.path or "id=" in u.query else None


# ---------------------------------------------------------------- sessions ---
@dataclass
class Session:
    token: str
    url: str
    info: dict
    chat_id: int
    created: float = field(default_factory=time.time)


class SessionStore:
    def __init__(self, ttl: float = SESSION_TTL):
        self.ttl = ttl
        self._items: dict = {}

    def new(self, url: str, info: dict, chat_id: int) -> Session:
        self.purge()
        s = Session(secrets.token_urlsafe(6), url, info, chat_id)
        self._items[s.token] = s
        return s

    def get(self, token: str) -> Optional[Session]:
        s = self._items.get(token)
        if s and time.time() - s.created > self.ttl:
            self._items.pop(token, None)
            return None
        return s

    def drop(self, token: str) -> None:
        self._items.pop(token, None)

    def purge(self) -> None:
        now = time.time()
        for t in [t for t, s in self._items.items() if now - s.created > self.ttl]:
            self._items.pop(t, None)


# ----------------------------------------------------------------- buttons ---
def cb(token: str, key: str) -> str:
    return f"q:{token}:{key}"


def parse_cb(data: str):
    parts = (data or "").split(":", 2)
    if len(parts) != 3 or parts[0] != "q":
        return None
    return parts[1], parts[2]


def pick_heights(heights: list, below: Optional[int] = None, limit: int = 6) -> list:
    hs = [h for h in heights if below is None or h < below]
    std = [h for h in STANDARD_HEIGHTS if h in hs]
    chosen = std if std else sorted(hs, reverse=True)
    return chosen[:limit]


def quality_rows(token: str, info: dict, below: Optional[int] = None, audio: bool = True) -> list:
    """Rows of (label, callback_data). Quality buttons, then audio, then close."""
    rows: list = []
    if info.get("direct"):
        return [[("📥 Download file", cb(token, "file"))], [("✖ Close", cb(token, "x"))]]
    heights = pick_heights(info.get("heights") or [], below)
    buttons = []
    for h in heights:
        size = (info.get("sizes") or {}).get(h) or 0
        label = f"{h}p" + (f" · ~{human_size(size)}" if size else "")
        buttons.append((label, cb(token, str(h))))
    if not buttons and below is None:
        buttons.append(("Best quality", cb(token, "best")))
    for i in range(0, len(buttons), 2):
        rows.append(buttons[i:i + 2])
    if audio and info.get("has_audio", True) and below is None:
        rows.append([("🎧 Audio (m4a)", cb(token, "audio"))])
    rows.append([("✖ Close", cb(token, "x"))])
    return rows


def cancel_rows(token: str) -> list:
    return [[("⏹ Cancel", cb(token, "c"))]]


# -------------------------------------------------------------------- text ---
def fmt_duration(sec) -> str:
    if not sec:
        return "?"
    sec = int(sec)
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def compact(n) -> str:
    """18600000 -> 18.6M"""
    if n is None:
        return ""
    n = float(n)
    for unit, div in (("B", 1e9), ("M", 1e6), ("K", 1e3)):
        if n >= div:
            v = n / div
            return f"{v:.1f}".rstrip("0").rstrip(".") + unit
    return str(int(n))


def fmt_date(yyyymmdd) -> str:
    try:
        import datetime as _dt

        return _dt.datetime.strptime(str(yyyymmdd), "%Y%m%d").strftime("%b %d, %Y").replace(" 0", " ")
    except (ValueError, TypeError):
        return ""


def stats_lines(info: dict) -> str:
    """📅 date • ⏱ length • 👁 views • 👍 likes • 💬 comments   /   📺 channel • subs"""
    bits = []
    if fmt_date(info.get("upload_date")):
        bits.append(f"📅 {fmt_date(info['upload_date'])}")
    if info.get("duration"):
        bits.append(f"⏱ {fmt_duration(info['duration'])}")
    if info.get("view_count") is not None:
        bits.append(f"👁 {compact(info['view_count'])}")
    if info.get("like_count") is not None:
        bits.append(f"👍 {compact(info['like_count'])}")
    if info.get("comment_count") is not None:
        bits.append(f"💬 {compact(info['comment_count'])}")
    lines = [" • ".join(bits)] if bits else []
    if info.get("uploader"):
        chan = f"📺 {str(info['uploader'])[:60]}"
        if info.get("subscribers"):
            chan += f" • 👥 {compact(info['subscribers'])}"
        lines.append(chan)
    return "\n".join(lines)


def card_text(info: dict) -> str:
    """Caption for the thumbnail card (Telegram caption limit is 1024 chars)."""
    title = (info.get("title") or "video")[:150]
    return f"🎬 {title}\n{stats_lines(info)}\n\nPick a quality:".replace("\n\n\n", "\n\n")


def video_caption(info: dict, label: str, size_text: str) -> str:
    title = (info.get("title") or "video")[:300]
    return f"{title}\n{stats_lines(info)}\n\n{label} • {size_text}".replace("\n\n\n", "\n\n")[:1000]


def bar(percent: Optional[float], width: int = 10) -> str:
    if percent is None:
        return "▱" * width
    n = max(0, min(width, int(percent / 100 * width)))
    return "▰" * n + "▱" * (width - n)


def progress_text(icon: str, verb: str, label: str, p: dict) -> str:
    pct = p.get("percent")
    line = f"{bar(pct)} {pct:.0f}%" if pct is not None else f"{bar(None)} …"
    if p.get("total"):
        line += f"  {human_size(p.get('done') or 0)}/{human_size(p['total'])}"
    extra = []
    if p.get("speed"):
        extra.append(f"⚡ {human_size(p['speed'])}/s")
    if p.get("eta") is not None:
        extra.append(f"ETA {int(p['eta'])}s")
    return f"{icon} {verb} {label}\n{line}" + ("\n" + " • ".join(extra) if extra else "")


class Throttle:
    def __init__(self, interval: float = 3.0):
        self.interval = interval
        self._last = 0.0

    def allow(self) -> bool:
        now = time.monotonic()
        if now - self._last >= self.interval:
            self._last = now
            return True
        return False
