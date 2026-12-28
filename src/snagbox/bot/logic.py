"""Framework-free bot logic: parsing, sessions, button layout, text. Easy to test."""
from __future__ import annotations

import re
import secrets
import shutil
import time
from pathlib import Path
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


def extract_urls(text: Optional[str]) -> list:
    """Every different link in a message, in order."""
    return list(dict.fromkeys(m.rstrip(").,]>") for m in (x.group(0) for x in URL_RE.finditer(text or ""))))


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


def fmt_time(sec) -> str:
    sec = int(sec or 0)
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}h {m}m" if h else f"{m}m {s}s" if m else f"{s}s"


_STARTED = time.monotonic()


def system_line() -> str:
    """Free space, memory use and uptime; whatever Android lets us read."""
    out = []
    try:
        out.append(f"💽 {human_size(shutil.disk_usage(Path.home()).free)} free")
    except OSError:
        pass
    try:
        mem = dict(line.split(":", 1) for line in Path("/proc/meminfo").read_text().splitlines())
        total, free = int(mem["MemTotal"].split()[0]), int(mem["MemAvailable"].split()[0])
        out.append(f"🧠 RAM {100 - free * 100 // total}%")
    except (OSError, KeyError, ValueError):
        pass
    out.append(f"⏱ up {fmt_time(time.monotonic() - _STARTED)}")
    return "  ·  ".join(out)


def status_text(phase: str, name: str, p: dict, elapsed: float, where: str = "PM",
                files: Optional[tuple] = None, engine: str = "") -> str:
    """The live download/upload message. files = (number, count, bytes_before, bytes_all)."""
    down = phase == "Downloading"
    done, total = p.get("done") or 0, p.get("total") or 0
    pct = min(100.0, done / total * 100) if total else None
    speed = p.get("speed") or (done / elapsed if elapsed > 1 else 0)
    filled = int((pct or 0) / 100 * 12)
    gauge = "🟦" if down else "🟩"
    lines = [f"{'📥 PULLING IT IN' if down else '📤 SENDING IT OVER'}",
             f"🎬 {name[:120]}", "",
             gauge * filled + "⬜" * (12 - filled),
             f"╭ {f'{pct:.1f}% complete' if pct is not None else 'working…'}",
             f"├ 📦 {human_size(done)} of {human_size(total) if total else 'unknown'}",
             f"├ 🚀 {human_size(speed) + '/s' if speed else 'warming up'}"]
    left = f"{fmt_time((total - done) / speed)} left" if speed and total > done else "finishing"
    lines.append(f"├ ⏳ {fmt_time(elapsed)} gone  ·  {left if total else 'time unknown'}")
    if files and files[1] > 1:
        moved = files[2] + (done if down else total)
        lines.append(f"├ 🗂 file {files[0]} of {files[1]}  ·  {human_size(moved)}"
                     + (f" of {human_size(files[3])}" if files[3] else ""))
    if engine:
        lines.append(f"├ ⚙️ via {engine}")
    lines.append(f"╰ 📍 going to {where}")
    lines += ["", system_line()]
    return "\n".join(lines)


def split_referer(text: str) -> Optional[str]:
    """The page link in 'stream-link | page-link'."""
    _, bar_, after = (text or "").partition("|")
    return extract_url(after) if bar_ else None


def listing_card(listing) -> str:
    source = {"drive": "Google Drive", "mega": "Mega"}[listing.source]
    size = human_size(listing.size) if listing.size else "size unknown"
    if not listing.is_folder:
        return f"📄 {listing.title[:200]}\n📦 {size}\n🔗 {source}"
    names = "\n".join(f"• {i.name[:50]} ({human_size(i.size) if i.size else '?'})" for i in listing.items[:8])
    more = f"\n… and {len(listing.items) - 8} more" if len(listing.items) > 8 else ""
    return (f"📁 {listing.title[:150]}\n🗂 {len(listing.items)} files  •  📦 {size}\n🔗 {source}\n\n{names}{more}")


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
        audio_size = info.get("audio_size")
        rows.append([("🎧 Audio (m4a)" + (f" · ~{human_size(audio_size)}" if audio_size else ""),
                      cb(token, "audio"))])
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
