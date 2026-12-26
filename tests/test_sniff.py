import tempfile
import threading
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from snagbox import sniff
from snagbox.bot.logic import split_referer


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


class TestSniff(unittest.TestCase):
    def test_finds_streams_through_an_iframe(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "index.html").write_text(
                '<title>My  clip</title><video src="low.mp4"></video><video src="tiny.mp4"></video><video src="x_preview.mp4"></video><iframe src="player.html"></iframe>')
            Path(d, "player.html").write_text(
                '<script>var f={"file":"https:\\/\\/cdn.example\\/v\\/master.m3u8?t=1&u=2"}</script>')
            srv = ThreadingHTTPServer(("127.0.0.1", 0), partial(Quiet, directory=d))
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            try:
                base = f"http://127.0.0.1:{srv.server_port}"
                Path(d, "low.mp4").write_bytes(b"x" * (2 * 1024 * 1024))
                Path(d, "tiny.mp4").write_bytes(b"x" * 100)
                title, streams = sniff.find_streams(base + "/index.html")
            finally:
                srv.shutdown()
                srv.server_close()
        self.assertEqual(title, "My clip")
        self.assertEqual(streams, [("https://cdn.example/v/master.m3u8?t=1&u=2", base + "/player.html"),
                                   (base + "/low.mp4", base + "/index.html")])

    def test_referer_syntax(self):
        self.assertEqual(split_referer("https://a/x.m3u8 | https://site/page"), "https://site/page")
        self.assertIsNone(split_referer("https://a/x.m3u8"))
