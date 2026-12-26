"""Real-browser stream finder: open the page, press play, watch what the player requests.

Optional. Needs Playwright (Colab or a PC, not Termux):
    pip install playwright && playwright install --with-deps chromium
It doesn't sign in, solve CAPTCHAs or touch DRM.
"""
from __future__ import annotations

import importlib.util
import os
import time
from urllib.parse import urlparse

PLAY_BUTTONS = (".vjs-big-play-button", ".jw-icon-display", ".plyr__control--overlaid", "[aria-label*='play' i]",
                "[class*='play-button' i]", "[class*='playbtn' i]", "[id*='play' i]", "video")
_TYPES = {"application/vnd.apple.mpegurl": "m3u8", "application/x-mpegurl": "m3u8",
          "audio/mpegurl": "m3u8", "application/dash+xml": "mpd", "video/mp4": "mp4", "video/webm": "webm"}


def available() -> bool:
    return importlib.util.find_spec("playwright") is not None


def stream_kind(url: str, content_type: str = "") -> str:
    """'m3u8', 'mpd', 'mp4', 'webm' or '' (pieces of a stream like .ts and .m4s don't count)."""
    path = urlparse(url).path.lower()
    if path.endswith((".ts", ".m4s")):
        return ""
    ext = path.rsplit(".", 1)[-1]
    if ext in ("m3u8", "mpd"):
        return ext
    found = _TYPES.get(content_type.split(";")[0].strip().lower(), "")
    return found or (ext if ext in ("mp4", "webm") else "")


def _press_play(page) -> None:
    for frame in page.frames:  # the player is often inside an iframe
        try:
            frame.evaluate("document.querySelectorAll('video').forEach(v => {v.muted = true; v.play()"
                           ".catch(() => {})})")
            for selector in PLAY_BUTTONS:
                button = frame.locator(selector).first
                if button.count() and button.is_visible():
                    button.click(timeout=1000)
                    return
        except Exception:  # noqa: BLE001 - detached or blocked frame
            continue
    size = page.viewport_size
    page.mouse.click(size["width"] / 2, size["height"] / 3)


def capture(url: str, wait: float = 25) -> tuple:
    """(page title, {stream url: referer}) seen while the page played."""
    from playwright.sync_api import sync_playwright

    found: dict = {}
    title = ""
    # Chromium refuses to start as root (Colab) with its sandbox on.
    args = ["--autoplay-policy=no-user-gesture-required"]
    root = hasattr(os, "geteuid") and os.geteuid() == 0
    with sync_playwright() as p:
        browser = p.chromium.launch(args=args, chromium_sandbox=not root)
        try:
            context = browser.new_context(viewport={"width": 1280, "height": 720}, accept_downloads=False)

            def seen(response):
                try:
                    if response.ok and stream_kind(response.url, response.headers.get("content-type", "")):
                        request = response.request
                        found.setdefault(response.url, request.headers.get("referer") or url)
                except Exception:  # noqa: BLE001 - the page may already be closing
                    pass

            context.on("response", seen)
            page = context.new_page()
            context.on("page", lambda popup: popup is not page and popup.close())  # ad pop-ups
            page.goto(url, wait_until="domcontentloaded", timeout=30000)
            end = time.monotonic() + wait
            page.wait_for_timeout(2500)
            title = page.title()
            clicks, first_hit = 0, None
            while time.monotonic() < end:
                if clicks < 3:  # the first click often only opens an advert
                    _press_play(page)
                    clicks += 1
                page.wait_for_timeout(2500)
                if found:
                    first_hit = first_hit or time.monotonic()
                    if clicks >= 2 and time.monotonic() - first_hit > 5:
                        break
        finally:
            browser.close()
    return title, found
