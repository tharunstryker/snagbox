"""Public Google Drive files and folders, without an API key or extra packages."""
from __future__ import annotations

import html
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Optional
from urllib.parse import unquote, urlencode, urlparse

from yt_dlp.utils import DownloadError

from .cloud import MAX_FILES, Item, Listing, clean_name, open_url, stream


def parse(url: str) -> Optional[tuple]:
    """(kind, id, resourcekey) for a Drive link, else None."""
    u = urlparse(url)
    if u.hostname not in ("drive.google.com", "drive.usercontent.google.com", "docs.google.com"):
        return None
    key = re.search(r"[?&]resourcekey=([\w-]+)", url)
    key = key.group(1) if key else ""
    m = re.search(r"/folders/([\w-]+)", u.path)
    if m:
        return "folder", m.group(1), key
    m = re.search(r"/d/([\w-]+)", u.path) or re.search(r"(?:^|&)id=([\w-]+)", u.query)
    return ("file", m.group(1), key) if m else None


def _file_url(fid: str, key: str = "") -> str:
    q = {"id": fid, "export": "download", "confirm": "t"}
    if key:
        q["resourcekey"] = key
    return "https://drive.usercontent.google.com/download?" + urlencode(q)


def _header_name(disposition: str) -> str:
    m = re.search(r"filename\*=UTF-8''([^;]+)", disposition, re.I)
    if m:
        return unquote(m.group(1))
    m = re.search(r'filename="([^"]*)"', disposition)
    if not m:
        return ""
    try:  # headers arrive as latin-1, Drive sends UTF-8 bytes
        return m.group(1).encode("latin-1").decode("utf-8")
    except UnicodeError:
        return m.group(1)


def _open(fid: str, key: str, headers: Optional[dict] = None):
    r = open_url(_file_url(fid, key), headers=headers)
    disposition = r.headers.get("Content-Disposition") or ""
    if not disposition:
        r.close()
        raise DownloadError("Drive didn't send a file. Check it's shared with 'Anyone with the link', "
                            "or its daily download limit is used up.")
    return r, _header_name(disposition)


def _info(fid: str, key: str, fallback: str = "drive-file") -> tuple:
    """(name, size) using a one-byte request."""
    r, name = _open(fid, key, {"Range": "bytes=0-0"})
    with r:
        m = re.search(r"/(\d+)$", r.headers.get("Content-Range") or "")
        size = int(m.group(1)) if m else int(r.headers.get("Content-Length") or 0)
    return name or fallback, size


def parse_folder(page: str) -> tuple:
    """(title, [(kind, id, name)]) from Drive's embedded folder page."""
    title = re.search(r"<title>(.*?)</title>", page, re.S)
    entries = []
    for block in re.split(r'class="flip-entry"', page)[1:]:
        link = re.search(r'href="https://(?:drive|docs)\.google\.com/([^"]+)"', block)
        name = re.search(r'class="flip-entry-title">(.*?)</div>', block, re.S)
        if not link or not name:
            continue
        href = html.unescape(link.group(1))
        folder = re.search(r"folders/([\w-]+)", href)
        file = re.search(r"file/d/([\w-]+)", href)
        if folder:
            entries.append(("folder", folder.group(1), html.unescape(name.group(1)).strip()))
        elif file:
            entries.append(("file", file.group(1), html.unescape(name.group(1)).strip()))
    return (html.unescape(title.group(1)).strip() if title else "Drive folder"), entries


def _walk(fid: str, sub: str, out: list, seen: set) -> str:
    seen.add(fid)
    with open_url(f"https://drive.google.com/embeddedfolderview?id={fid}") as r:
        title, entries = parse_folder(r.read().decode("utf-8", "replace"))
    for kind, eid, name in entries:
        if len(out) >= MAX_FILES:
            raise DownloadError(f"That folder has more than {MAX_FILES} files.")
        if kind == "file":
            out.append(Item(clean_name(name), 0, sub, {"id": eid}))
        elif eid not in seen and sub.count("/") < 5:
            _walk(eid, f"{sub}/{clean_name(name, 'folder')}".strip("/"), out, seen)
    return title


def resolve(url: str) -> Listing:
    parsed = parse(url)
    if not parsed:
        raise DownloadError("That isn't a Drive file or folder link.")
    kind, fid, key = parsed
    if kind == "file":
        name, size = _info(fid, key)
        name = clean_name(name)
        return Listing("drive", name, [Item(name, size, data={"id": fid, "key": key})])
    items: list = []
    title = _walk(fid, "", items, set())
    if not items:
        raise DownloadError("No downloadable files found. Is the folder shared with 'Anyone with the link'?")

    def fill(item: Item) -> None:
        try:
            item.size = _info(item.data["id"], "")[1]
        except Exception:  # noqa: BLE001 - size stays unknown, the download will report the error
            pass

    with ThreadPoolExecutor(6) as pool:
        list(pool.map(fill, items))
    return Listing("drive", clean_name(title, "Drive folder"), items, True)


def fetch(item: Item, outdir: Path, limits=None, on_progress=None, cancel=None) -> Path:
    r, name = _open(item.data["id"], item.data.get("key", ""))
    with r:
        total = int(r.headers.get("Content-Length") or item.size or 0)
        return stream(r, Path(outdir) / clean_name(name or item.name), total, limits, on_progress, cancel)
