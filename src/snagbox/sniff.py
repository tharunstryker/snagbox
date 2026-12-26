"""Find video streams on a page yt-dlp doesn't support.

Reads the page and its embedded players for .m3u8 / .mpd / .mp4 / .webm links. With Playwright installed,
browser.py runs the page first. Neither touches DRM.
"""
from __future__ import annotations

import html
import logging
import re
import urllib.request
from urllib.parse import urljoin, urlparse

MAX_PAGE = 3 * 1024 * 1024
MAX_PAGES = 6
log = logging.getLogger("snagbox.sniff")
ORDER = ("m3u8", "mpd", "mp4", "webm")
_MEDIA = r"\.(?:m3u8|mpd|mp4|webm)(?:\?[^\s\"'<>\\]*)?"
_ABSOLUTE = re.compile(r"https?://[^\s\"'<>\\]+?" + _MEDIA + r"(?=[\s\"'<>\\]|$)", re.I)
_QUOTED = re.compile(r"[\"']([^\"'\s<>]+?" + _MEDIA + r")[\"']", re.I)
_FRAME = re.compile(r"<(?:iframe|embed)[^>]+?(?:data-)?src=[\"']([^\"']+)[\"']", re.I)


def _get(url: str, referer: str = "") -> tuple:
    headers = {"User-Agent": "Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 Chrome/120 Mobile Safari/537.36"}
    if referer:
        headers["Referer"] = referer
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=15) as r:
        if "text" not in (r.headers.get("Content-Type") or "text"):
            return "", r.geturl()
        return r.read(MAX_PAGE).decode("utf-8", "replace"), r.geturl()


def scan(page: str, base: str) -> tuple:
    """(media links, embedded frame links) found in one page's source."""
    text = html.unescape(page.replace("\\/", "/").replace("\\u002F", "/").replace("\\u0026", "&"))
    media = _ABSOLUTE.findall(text) + [urljoin(base, m) for m in _QUOTED.findall(text)]
    frames = [urljoin(base, f) for f in _FRAME.findall(text)]
    web = lambda u: urlparse(u).scheme in ("http", "https")
    return list(dict.fromkeys(filter(web, media))), list(dict.fromkeys(filter(web, frames)))


def kind(url: str) -> str:
    return urlparse(url).path.rsplit(".", 1)[-1].lower()


# Sites play short silent clips before you press play. They aren't the video.
_PREVIEW = re.compile(r"preview|teaser|thumb|trailer|sprite|hover|sample|gif", re.I)
MIN_CLIP = 1024 * 1024


def _size(url: str, referer: str) -> int:
    """File size from a one-byte request, 0 if the server won't say."""
    headers = {"User-Agent": "Mozilla/5.0", "Referer": referer, "Range": "bytes=0-0"}
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=8) as r:
            m = re.search(r"/(\d+)$", r.headers.get("Content-Range") or "")
            return int(m.group(1) if m else r.headers.get("Content-Length") or 0)
    except Exception:  # noqa: BLE001
        return 0


def drop_previews(found: dict) -> list:
    """[(stream, referer)] without preview clips; playlists first, then the biggest files."""
    keep = []
    for link, page in found.items():
        if _PREVIEW.search(urlparse(link).path):
            continue
        size = _size(link, page) if kind(link) in ("mp4", "webm") else 0
        if 0 < size < MIN_CLIP:
            continue
        rank = ORDER.index(kind(link)) if kind(link) in ("m3u8", "mpd") else 2
        keep.append((rank, -size, len(keep), link, page))
    return [(link, page) for *_, link, page in sorted(keep)]


def find_streams(url: str, limit: int = 8) -> tuple:
    """Like scan_pages, but press play in a real browser first when Playwright is installed."""
    from . import browser

    if browser.available():
        try:
            title, found = browser.capture(url)
            streams = drop_previews(found)
            if streams:
                return " ".join(title.split()) or "video", streams[:limit]
        except Exception as e:  # noqa: BLE001 - fall back to reading the page source
            log.warning("browser scan failed: %s", e)
    return scan_pages(url, limit)


def scan_pages(url: str, limit: int = 8) -> tuple:
    """(page title, [(stream url, referer)]), best kinds first. Empty list if nothing found."""
    title, found, seen = "", {}, set()
    todo = [(url, "", 0)]
    while todo and len(seen) < MAX_PAGES:
        page_url, referer, depth = todo.pop(0)
        if page_url in seen:
            continue
        seen.add(page_url)
        try:
            page, final = _get(page_url, referer)
        except Exception:  # noqa: BLE001 - a dead embed must not stop the others
            continue
        if not title:
            m = re.search(r"<title[^>]*>(.*?)</title>", page, re.S | re.I)
            title = " ".join(html.unescape(m.group(1)).split()) if m else ""
        media, frames = scan(page, final)
        for link in media:
            found.setdefault(link, final)   # the page that holds it is its referer
        if depth < 2:
            todo += [(f, final, depth + 1) for f in frames]
    streams = drop_previews(dict(list(found.items())[:30]))
    return title or "video", streams[:limit]
