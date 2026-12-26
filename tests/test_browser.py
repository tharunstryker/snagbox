import tempfile
import threading
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from snagbox import browser, sniff


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


def can_launch():
    if not browser.available():
        return False
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            p.chromium.launch(chromium_sandbox=False).close()
        return True
    except Exception:  # noqa: BLE001
        return False


class TestKinds(unittest.TestCase):
    def test_kinds(self):
        self.assertEqual(browser.stream_kind("https://a/x.m3u8?k=1"), "m3u8")
        self.assertEqual(browser.stream_kind("https://a/play", "application/x-mpegURL"), "m3u8")
        self.assertEqual(browser.stream_kind("https://a/seg1.ts", "video/mp2t"), "")


@unittest.skipUnless(can_launch(), "needs Playwright and Chromium")
class TestCapture(unittest.TestCase):
    def test_stream_that_only_appears_after_play(self):
        # The address is assembled by script on click, so reading the source can't find it.
        with tempfile.TemporaryDirectory() as d:
            Path(d, "index.html").write_text(
                '<title>Tap to play</title><button id="play" onclick="fetch([\'movie\',\'m3u8\'].join(\'.\'))">'
                'Play</button><video src="intro_preview.mp4"></video>')
            Path(d, "movie.m3u8").write_text("#EXTM3U\n")
            Path(d, "intro_preview.mp4").write_bytes(b"x" * 100)
            srv = ThreadingHTTPServer(("127.0.0.1", 0), partial(Quiet, directory=d))
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            try:
                base = f"http://127.0.0.1:{srv.server_port}"
                self.assertEqual(sniff.scan_pages(base + "/index.html")[1], [])
                title, streams = sniff.find_streams(base + "/index.html")
            finally:
                srv.shutdown()
                srv.server_close()
        self.assertEqual((title, [s for s, _ in streams]), ("Tap to play", [base + "/movie.m3u8"]))
