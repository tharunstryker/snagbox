"""Find video streams on a page yt-dlp doesn't support.

Reads the page and its embedded players for .m3u8 / .mpd / .mp4 / .webm links. It doesn't
run JavaScript, and it doesn't touch DRM.
"""
from __future__ import annotations

import html
import re
import urllib.request
from urllib.parse import urljoin, urlparse

MAX_PAGE = 3 * 1024 * 1024
MAX_PAGES = 6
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


def find_streams(url: str, limit: int = 8) -> tuple:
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
    streams = sorted(found.items(), key=lambda kv: ORDER.index(kind(kv[0])) if kind(kv[0]) in ORDER else 9)
    return title or "video", streams[:limit]
