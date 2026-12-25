"""snagbox core: the download logic shared by the CLI and (later) the Telegram bot.

Nothing in here prints or asks questions, so a bot can reuse it as-is.
"""
from __future__ import annotations

import importlib.util
import os
import re
import shutil
import socket
import sys
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import unquote, urlparse

import yt_dlp
from yt_dlp.utils import DownloadError

Progress = Callable[[dict], None]


# ----------------------------------------------------------------- errors ---
class LimitError(Exception):
    """A download hit one of the limits. kind: total | stall | size | cancelled"""

    def __init__(self, kind: str, detail: str = ""):
        super().__init__(f"{kind}: {detail}" if detail else kind)
        self.kind = kind
        self.detail = detail


class BlockedError(Exception):
    """The site refused this connection (bot check, rate limit)."""


class GeoBlockedError(BlockedError):
    """The site geo-blocked or age-gated this IP (common on US Colab servers)."""


class NetworkError(Exception):
    """Could not reach the site at all (DNS failure, no internet)."""


# ----------------------------------------------------------------- limits ---
@dataclass
class Limits:
    """0 means 'off'. The CLI runs with no limits; the bot uses Limits.bot()."""

    max_total: float = 0   # seconds for the whole download
    stall: float = 0       # seconds with no new bytes
    max_size: int = 0      # bytes

    @classmethod
    def bot(cls) -> "Limits":
        return cls(max_total=600, stall=60, max_size=2 * 1024**3)

    @property
    def enabled(self) -> bool:
        return bool(self.max_total or self.stall or self.max_size)


def limit_message(err: Exception) -> str:
    """User-facing text for a failed download (used by the bot, handy in the CLI)."""
    if isinstance(err, NetworkError):
        return "📡 Couldn't reach the site. Check your internet and try again."
    if isinstance(err, GeoBlockedError):
        return (
            "🌍 This site geo-blocked or age-gated this server's IP (common on US Colab VMs).\n"
            "Use a proxy outside blocked regions (SNAGBOX_PROXY or /proxy in Telegram), or try another link."
        )
    if isinstance(err, BlockedError):
        return "🚫 The site blocked this connection (bot check). Try another link or network, or use cookies."
    if isinstance(err, LimitError):
        if err.kind == "total":
            return f"⏱ This link took too long ({err.detail}), so I cancelled it.\nTry another link, or pick a lower quality."
        if err.kind == "stall":
            return "⏱ The link stopped sending data, so I cancelled it.\nTry another link, or pick a lower quality."
        if err.kind == "size":
            return f"📦 Too big ({err.detail}). Pick a lower quality or try another link."
        if err.kind == "cancelled":
            return "⏹ Cancelled."
    return f"✗ Download failed: {err}"


def _gb_or_mb(n: float) -> str:
    return f"{n / 1024**3:.1f} GB" if n >= 1024**3 else f"{n / 1024**2:.1f} MB"


def _socket_timeout(limits: Limits) -> float:
    if limits.stall:
        return max(3.0, min(20.0, float(limits.stall)))
    return 20.0


# -------------------------------------------------------------- locations ---
def is_termux() -> bool:
    return "com.termux" in os.environ.get("PREFIX", "")


def is_colab() -> bool:
    return "google.colab" in sys.modules or "COLAB_RELEASE_TAG" in os.environ


def default_dir() -> Path:
    env = os.environ.get("SNAGBOX_DIR") or os.environ.get("DL_DIR")
    if env:
        return Path(env).expanduser()
    if is_termux():
        return Path.home() / "storage" / "downloads"
    if is_colab():
        return Path("/content/downloads")
    return Path.home() / "Downloads"


# ------------------------------------------------------------------ links ---
def normalize_url(url: str) -> str:
    """Swap to a mirror domain that works where the main one fails."""
    return re.sub(r"^(https?://(?:[\w-]+\.)?pornhub)\.com(?=[/:?#]|$)", r"\1.org", url.strip(), flags=re.I)


# ------------------------------------------------------ yt-dlp base options ---
def js_runtimes() -> Optional[dict]:
    """YouTube needs a JavaScript runtime. Use whichever of deno/node/bun is installed."""
    forced = os.environ.get("SNAGBOX_JS")
    names = [forced] if forced else ["deno", "node", "bun"]
    for name in names:
        path = shutil.which(name)
        if path:
            return {name: {"path": path}}
    return None


def has_impersonate() -> bool:
    """True if curl_cffi is installed so yt-dlp can impersonate browsers."""
    return importlib.util.find_spec("curl_cffi") is not None


def _config_dir() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "snagbox"


def cookies_path(explicit: Optional[str] = None) -> Optional[Path]:
    """--cookies FILE, else env SNAGBOX_COOKIES, else ~/.config/snagbox/cookies.txt."""
    cand = explicit or os.environ.get("SNAGBOX_COOKIES")
    if cand:
        return Path(cand).expanduser()
    cfg = _config_dir() / "cookies.txt"
    return cfg if cfg.is_file() else None


def proxy_url(explicit: Optional[str] = None) -> Optional[str]:
    """--proxy URL, else ~/.config/snagbox/proxy.txt (runtime override), else env SNAGBOX_PROXY."""
    if explicit:
        return explicit.strip() or None
    pf = _config_dir() / "proxy.txt"
    if pf.is_file():
        saved = pf.read_text(encoding="utf-8").strip()
        if saved:
            return saved
    env = os.environ.get("SNAGBOX_PROXY", "").strip()
    return env or None


def redact_proxy(url: Optional[str]) -> str:
    """Hide username:password when displaying a proxy URL in status messages."""
    if not url:
        return "off"
    p = urlparse(url)
    if p.username or p.password:
        host = p.hostname or ""
        port = f":{p.port}" if p.port else ""
        return f"{p.scheme}://***@{host}{port}"
    return url


def ydl_base_opts(cookies: Optional[str] = None, proxy: Optional[str] = None) -> dict:
    """Options every yt-dlp call needs (the Python API does not read yt-dlp config files)."""
    opts: dict = {}
    rt = js_runtimes()
    if rt:
        opts["js_runtimes"] = rt
    cf = cookies_path(cookies)
    if cf:
        if not cf.is_file():
            raise FileNotFoundError(f"cookies file not found: {cf}")
        opts["cookiefile"] = str(cf)
    px = proxy_url(proxy)
    if px:
        opts["proxy"] = px
    return opts


# ---------------------------------------------------------------- formats ---
def fmt_for_height(height: int) -> str:
    """Best video+audio up to `height`.

    Tries rows with a known height first; only if there are none, accepts rows whose
    height the site doesn't report (the 'unknown' rows). One pass, no retries.
    """
    return (
        f"bv*[height<={height}]+ba/b[height<={height}]"
        f"/bv*[height<=?{height}]+ba/b[height<=?{height}]"
    )


# --------------------------------------------------------- limit watchdog ---
class _Watch:
    def __init__(self, limits: Limits, on_progress: Optional[Progress], cancel: Optional[threading.Event]):
        self.limits = limits
        self.on_progress = on_progress
        self.cancel = cancel
        self.start = time.monotonic()
        self.last_bytes = -1
        self.last_move = self.start

    def hook(self, d: dict) -> None:
        if d.get("status") != "downloading":
            return
        now = time.monotonic()
        lim = self.limits
        if self.cancel is not None and self.cancel.is_set():
            raise LimitError("cancelled")
        done = d.get("downloaded_bytes") or 0
        total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
        if done != self.last_bytes:
            self.last_bytes, self.last_move = done, now
        if lim.max_total and now - self.start > lim.max_total:
            raise LimitError("total", f"over {int(lim.max_total // 60) or 1} min")
        if lim.stall and now - self.last_move > lim.stall:
            raise LimitError("stall")
        if lim.max_size and total and total > lim.max_size:
            raise LimitError("size", _gb_or_mb(total))
        if self.on_progress:
            self.on_progress({
                "done": done,
                "total": total,
                "percent": (done / total * 100) if total else None,
                "speed": d.get("speed"),
                "eta": d.get("eta"),
            })


# ---------------------------------------------------------------- helpers ---
_PARTIAL = re.compile(r"(\.part(-Frag\d+)?|\.ytdl|\.aria2)$")


def _is_partial(name: str) -> bool:
    return bool(_PARTIAL.search(name)) or ".part-Frag" in name


def clean_partials(outdir: Path, only_id: Optional[str] = None) -> list[Path]:
    """Delete half-downloaded leftovers. With only_id, just that video's files."""
    removed: list[Path] = []
    outdir = Path(outdir)
    if not outdir.is_dir():
        return removed
    for p in outdir.iterdir():
        if not p.is_file():
            continue
        if only_id:
            if f"[{only_id}]" not in p.name:
                continue
            leftover_stream = re.search(r"\.f[\w-]+\.\w+$", p.name) is not None
            if not (_is_partial(p.name) or leftover_stream):
                continue
        elif not _is_partial(p.name):
            continue
        try:
            p.unlink()
            removed.append(p)
        except OSError:
            pass
    return removed


def list_files(outdir: Path, limit: int = 30) -> list[Path]:
    """Finished files, newest first (no folders, hidden files or partials)."""
    outdir = Path(outdir)
    if not outdir.is_dir():
        return []
    files = [p for p in outdir.iterdir()
             if p.is_file() and not p.name.startswith(".") and not _is_partial(p.name)]
    files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return files[:limit]


def human_size(n: float) -> str:
    for unit in ("B", "K", "M", "G"):
        if n < 1024 or unit == "G":
            return f"{n:.0f}{unit}" if unit == "B" else f"{n:.1f}{unit}"
        n /= 1024
    return f"{n:.1f}G"


def _unwrap(exc: BaseException) -> BaseException:
    """yt-dlp wraps errors raised inside hooks; dig our own errors back out."""
    seen = set()
    cur: Optional[BaseException] = exc
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        if isinstance(cur, (LimitError, BlockedError, NetworkError)):
            return cur
        info = getattr(cur, "exc_info", None)
        nxt = info[1] if info and len(info) > 1 else None
        cur = nxt or cur.__cause__ or cur.__context__
    return exc


def _classify(exc: BaseException, limits: Limits) -> BaseException:
    inner = _unwrap(exc)
    if inner is not exc:
        return inner
    msg = str(exc).lower()
    if any(s in msg for s in (
        "redirection detected",
        "geo-restricted",
        "geo restricted",
        "not available in your country",
        "age verification",
        "verify your age",
    )):
        return GeoBlockedError(str(exc))
    if any(s in msg for s in ("not a bot", "sign in to confirm", "http error 429")):
        return BlockedError(str(exc))
    if any(s in msg for s in ("failed to resolve", "no address associated", "network is unreachable",
                              "name or service not known", "temporary failure in name resolution")):
        return NetworkError(str(exc))
    if limits.stall and ("timed out" in msg or "timeout" in msg):
        return LimitError("stall")
    return exc


def _first_entry(info: dict) -> dict:
    if info and info.get("_type") == "playlist":
        entries = [e for e in (info.get("entries") or []) if e]
        if not entries:
            raise DownloadError("Playlist is empty")
        return entries[0]
    return info


def _estimate_size(info: dict) -> int:
    parts = info.get("requested_formats") or [info]
    total = 0
    for f in parts:
        total += f.get("filesize") or f.get("filesize_approx") or 0
    return int(total)


def _has_video(f: dict) -> bool:
    ext = (f.get("ext") or "").lower()
    if ext in ("mhtml", "jpg", "jpeg", "png", "webp"):
        return False
    return f.get("vcodec") not in (None, "none")


def _has_audio(f: dict) -> bool:
    ext = (f.get("ext") or "").lower()
    if ext in ("mhtml", "jpg", "jpeg", "png", "webp"):
        return False
    return f.get("acodec") not in (None, "none")


def _is_playable_format(f: dict) -> bool:
    ext = (f.get("ext") or "").lower()
    if ext in ("mhtml", "jpg", "jpeg", "png", "webp"):
        return False
    # Accept formats with video or audio, OR generic formats where codecs aren't reported
    # as long as it has a download URL and isn't explicitly none/none.
    v, a = f.get("vcodec"), f.get("acodec")
    if v == "none" and a == "none":
        return False
    return bool(f.get("url") or f.get("manifest_url"))


def _no_formats_message() -> str:
    hints = []
    if is_colab() and not proxy_url():
        hints.append("Colab's US IP is often age-gated/geo-blocked by this site (set SNAGBOX_PROXY or /proxy)")
    if not has_impersonate():
        hints.append("browser impersonation (curl_cffi) is not installed")
    if not hints:
        hints.append("the site may have geo-blocked/age-gated this IP, or yt-dlp needs an update")
    return "No playable video formats found: " + "; ".join(hints) + "."


# --------------------------------------------------------------- download ---
def download(
    url: str,
    fmt: str,
    outdir: Path,
    limits: Optional[Limits] = None,
    on_progress: Optional[Progress] = None,
    quiet: bool = False,
    cancel: Optional[threading.Event] = None,
    cookies: Optional[str] = None,
    prefer_compat: bool = True,
    audio_only: bool = False,
    proxy: Optional[str] = None,
) -> Path:
    """Download one video with yt-dlp.

    prefer_compat: prefer H.264 + AAC in an .mp4 (plays everywhere, incl. phones with no
    AV1 decoder). Set False for yt-dlp's default pick (often smaller AV1/VP9 + Opus).
    Returns the final file path.

    Raises LimitError (timeout/stall/size/cancelled), BlockedError, NetworkError, or yt_dlp's
    DownloadError. Partial files of a failed download are cleaned up.
    """
    limits = limits or Limits()
    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    watch = _Watch(limits, on_progress, cancel)
    opts = {
        **ydl_base_opts(cookies, proxy),
        "format": fmt,
        "outtmpl": str(outdir / "%(title).120B [%(id)s].%(ext)s"),
        "noplaylist": True,
        "concurrent_fragment_downloads": 8,
        "progress_hooks": [watch.hook],
        "socket_timeout": _socket_timeout(limits),
        "retries": 1 if limits.stall else 3,
        "fragment_retries": 1 if limits.stall else 5,
        "windowsfilenames": is_termux(),   # Android storage dislikes : ? " etc.
        "quiet": quiet,
        "no_warnings": quiet,
        "noprogress": quiet,
    }
    if audio_only:
        opts["format"] = "ba[ext=m4a]/ba/b"
        opts["postprocessors"] = [{"key": "FFmpegExtractAudio", "preferredcodec": "m4a", "preferredquality": "0"}]
    elif prefer_compat:
        opts["format_sort"] = ["res", "vcodec:h264", "acodec:aac"]
        opts["merge_output_format"] = "mp4"
    vid: Optional[str] = None
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = _first_entry(ydl.extract_info(normalize_url(url), download=False))
            vid = info.get("id")
            if limits.max_size:
                est = _estimate_size(info)
                if est > limits.max_size:
                    raise LimitError("size", _gb_or_mb(est))
            result = ydl.process_ie_result(info, download=True)
            dl_list = (result or {}).get("requested_downloads") or []
            path = dl_list[0].get("filepath") if dl_list else None
            return Path(path) if path else Path(ydl.prepare_filename(info))
    except BaseException as exc:  # noqa: BLE001 - we re-raise below
        if vid:
            clean_partials(outdir, only_id=vid)
        if isinstance(exc, KeyboardInterrupt):
            raise
        if "no video formats found" in str(exc).lower():
            raise DownloadError(_no_formats_message()) from None
        err = _classify(exc, limits)
        if err is exc:
            raise
        raise err from None


def pick_thumbnail(info: dict) -> Optional[str]:
    """Best jpg/png thumbnail URL (Telegram dislikes webp), else whatever yt-dlp gives."""
    cands = []
    for t in info.get("thumbnails") or []:
        u = t.get("url") or ""
        if not u.startswith("http"):
            continue
        path = u.split("?")[0].lower()
        ok_type = path.endswith((".jpg", ".jpeg", ".png"))
        w = t.get("width") or 0
        cands.append((ok_type, min(w, 1280) if w else 0, t.get("preference") or 0, u))
    good = [c for c in cands if c[0]]
    if good:
        return max(good, key=lambda c: (c[1], c[2]))[3]
    return info.get("thumbnail") or (cands[-1][3] if cands else None)


def probe(url: str, cookies: Optional[str] = None, proxy: Optional[str] = None) -> dict:
    """Look at a link without downloading: title, duration, available heights, rough sizes."""
    opts = {
        **ydl_base_opts(cookies, proxy),
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "socket_timeout": 20,
        "retries": 1,
        "extractor_retries": 1,
        "ignore_no_formats_error": True,
    }
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = _first_entry(ydl.extract_info(normalize_url(url), download=False))
    except BaseException as exc:  # noqa: BLE001
        if isinstance(exc, KeyboardInterrupt):
            raise
        if "no video formats found" in str(exc).lower():
            raise DownloadError(_no_formats_message()) from None
        err = _classify(exc, Limits())
        if err is exc:
            raise
        raise err from None

    formats = info.get("formats") or []
    playable = [f for f in formats if _is_playable_format(f)]
    direct_ext = (info.get("ext") or "").lower()
    has_direct = bool(info.get("url")) and direct_ext not in ("html", "htm", "mhtml", "unknown_video")

    # Don't offer a broken "Best quality" button when the site gave us no playable media
    # (e.g. only storyboards or an age-verification interstitial).
    if not playable and not has_direct and info.get("live_status") != "is_upcoming":
        raise DownloadError(_no_formats_message())

    def size_of(f: dict) -> int:
        return int(f.get("filesize") or f.get("filesize_approx") or 0)

    best_audio = max((size_of(f) for f in playable if _has_audio(f) and not _has_video(f)), default=0)
    by_height: dict = {}
    for f in playable:
        h = f.get("height")
        if _has_video(f) and h:
            by_height[h] = max(by_height.get(h, 0), size_of(f))
    heights = sorted(by_height, reverse=True)
    return {
        "id": info.get("id"),
        "title": info.get("title") or "video",
        "duration": info.get("duration"),
        "uploader": info.get("uploader") or info.get("channel"),
        "upload_date": info.get("upload_date"),
        "view_count": info.get("view_count"),
        "like_count": info.get("like_count"),
        "comment_count": info.get("comment_count"),
        "subscribers": info.get("channel_follower_count"),
        "thumbnail": pick_thumbnail(info),
        "heights": heights,
        "sizes": {h: (sz + best_audio if sz else 0) for h, sz in by_height.items()},
        "has_audio": any(_has_audio(f) for f in playable) or not playable,
        "is_live": bool(info.get("is_live")),
    }


def fetch_file(
    url: str,
    outdir: Path,
    limits: Optional[Limits] = None,
    on_progress: Optional[Progress] = None,
    cancel: Optional[threading.Event] = None,
) -> Path:
    """Plain direct-link download with resume (no yt-dlp)."""
    limits = limits or Limits()
    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    # decode first, THEN take the last part, so "%2F" can't escape the download folder
    name = os.path.basename(unquote(urlparse(url).path)).lstrip(".") or "download.bin"
    dest = outdir / name
    part = outdir / (name + ".part")
    have = part.stat().st_size if part.exists() else 0
    headers = {"User-Agent": "Mozilla/5.0"}
    if have:
        headers["Range"] = f"bytes={have}-"
    watch = _Watch(limits, on_progress, cancel)
    try:
        with urllib.request.urlopen(
            urllib.request.Request(url, headers=headers), timeout=_socket_timeout(limits)
        ) as r:
            if have and r.status != 206:   # server ignored Range: start over
                have = 0
            total = int(r.headers.get("Content-Length") or 0) + have
            if limits.max_size and total > limits.max_size:
                raise LimitError("size", _gb_or_mb(total))
            with open(part, "ab" if have else "wb") as f:
                done = have
                while True:
                    chunk = r.read(1 << 16)
                    if not chunk:
                        break
                    f.write(chunk)
                    done += len(chunk)
                    watch.hook({"status": "downloading", "downloaded_bytes": done, "total_bytes": total})
        part.replace(dest)
        return dest
    except (socket.timeout, TimeoutError):
        if limits.enabled:
            part.unlink(missing_ok=True)
        raise LimitError("stall") from None
    except LimitError:
        part.unlink(missing_ok=True)
        raise
    except urllib.error.HTTPError as e:
        if e.code == 429:
            raise BlockedError(str(e)) from None
        raise


# gdown runs in its own process so a cancel or a time limit can really stop it.
_GDOWN = """
import os, sys
try:
    import gdown
except ImportError:
    sys.exit(3)
url, out = sys.argv[1], sys.argv[2] + os.sep
try:
    path = gdown.download(url, output=out, quiet=True)
except Exception as e:
    print("REASON:", " ".join(str(e).split()))
    sys.exit(1)
sys.exit(0 if path else 1)
"""


def drive_download_url(url: str) -> str:
    """Turn a share link (/file/d/ID/view) into the download form every gdown version accepts."""
    m = re.search(r"/file/d/([\w-]+)", url) or re.search(r"[?&]id=([\w-]+)", url)
    if not m:
        return url
    key = re.search(r"[?&]resourcekey=([\w-]+)", url)
    return f"https://drive.google.com/uc?id={m.group(1)}" + (f"&resourcekey={key.group(1)}" if key else "")


def fetch_gdrive(
    url: str,
    outdir: Path,
    limits: Optional[Limits] = None,
    on_progress: Optional[Progress] = None,
    cancel: Optional[threading.Event] = None,
    command: Optional[list] = None,
) -> Path:
    """Download one public Google Drive file into an EMPTY folder, with limits."""
    limits = limits or Limits()
    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    watch = _Watch(limits, on_progress, cancel)
    with tempfile.TemporaryFile() as log:
        proc = subprocess.Popen(
            [*(command or [sys.executable, "-c", _GDOWN]), drive_download_url(url), str(outdir)],
            stdout=log, stderr=log,
        )
        try:
            while True:
                code = proc.poll()
                done = sum(p.stat().st_size for p in outdir.glob("*") if p.is_file())
                if limits.max_size and done > limits.max_size:
                    raise LimitError("size", _gb_or_mb(done))
                if code is not None:
                    break
                watch.hook({"status": "downloading", "downloaded_bytes": done})
                time.sleep(0.5)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
        log.seek(0)
        output = log.read().decode("utf-8", "replace")
    if code == 3:
        raise DownloadError("Google Drive support is missing. Run: pip install gdown")
    files = [p for p in outdir.iterdir() if p.is_file() and not _is_partial(p.name)]
    if code != 0 or not files:
        reason = re.findall(r"^REASON: (.+)$", output, re.M)
        raise DownloadError("Drive didn't give me the file. "
                            + (reason[-1][:150] if reason else "Check it's shared as 'Anyone with the link'."))
    return max(files, key=lambda p: p.stat().st_size)
