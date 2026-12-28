"""Playlist helpers: list the videos and pick a range."""
import yt_dlp


def list_entries(url, opts=None):
    """Return video URLs of a playlist (None = unavailable), or [] if not a playlist."""
    base = {"quiet": True, "extract_flat": "in_playlist", "noplaylist": True}
    with yt_dlp.YoutubeDL({**base, **(opts or {})}) as ydl:
        info = ydl.extract_info(url, download=False)
    if not info or info.get("_type") != "playlist":
        return []
    links = []
    for entry in info.get("entries") or []:
        link = (entry or {}).get("url") or (entry or {}).get("webpage_url")
        links.append(link if str(link).startswith("http") else None)
    return links


def parse_range(text, total, limit=10):
    """'3' or '2-6' -> (start, end), counting from 1."""
    first, dash, last = text.strip().partition("-")
    start = int(first)
    end = int(last) if dash else start
    if not 1 <= start <= end <= total or end - start >= limit:
        raise ValueError(f"Pick 1-{total}, at most {limit} videos")
    return start, end
