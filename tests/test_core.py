"""Local tests: a tiny HTTP server stands in for real sites (no internet needed).
Run:  python -m unittest -v
"""
import os
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from snagbox import LimitError, Limits, clean_partials, download, fetch_file, fmt_for_height, list_files

PAYLOAD = os.urandom(200_000)


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _head(self, length, ctype="video/mp4", status=200, extra=None):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(length))
        self.send_header("Accept-Ranges", "bytes")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()

    def do_HEAD(self):
        size = {"/big.mp4": 50_000_000, "/drip.mp4": 10_000_000, "/hang.mp4": 5_000_000}.get(self.path, len(PAYLOAD))
        self._head(size, "application/zip" if self.path.endswith(".zip") else "video/mp4")

    def do_GET(self):
        p = self.path
        try:
            if p in ("/ok.mp4", "/file.zip"):
                rng = self.headers.get("Range")
                if rng:
                    start = int(rng.split("=")[1].split("-")[0])
                    body = PAYLOAD[start:]
                    self._head(len(body), "application/zip", 206,
                               {"Content-Range": f"bytes {start}-{len(PAYLOAD)-1}/{len(PAYLOAD)}"})
                else:
                    body = PAYLOAD
                    self._head(len(body), "application/zip" if p.endswith(".zip") else "video/mp4")
                self.wfile.write(body)
            elif p == "/drip.mp4":          # keeps sending, but far too slowly
                self._head(10_000_000)
                while True:
                    self.wfile.write(b"x" * 1024)
                    self.wfile.flush()
                    time.sleep(0.2)
            elif p == "/hang.mp4":          # sends a little, then goes silent
                self._head(5_000_000)
                self.wfile.write(b"x" * 10_000)
                self.wfile.flush()
                time.sleep(30)
            elif p == "/big.mp4":
                self._head(50_000_000)
                for _ in range(50):
                    self.wfile.write(b"x" * 1_000_000)
            else:
                self.send_error(404)
        except (BrokenPipeError, ConnectionResetError):
            pass


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        cls.srv.daemon_threads = True
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())


class TestPlain(Base):
    def test_fmt_strings(self):
        f = fmt_for_height(720)
        self.assertTrue(f.startswith("bv*[height<=720]+ba/b[height<=720]"))
        self.assertIn("<=?720", f)

    def test_download_ok(self):
        path = download(self.base + "/ok.mp4", fmt_for_height(720), self.tmp, quiet=True)
        self.assertTrue(path.exists())
        self.assertEqual(path.stat().st_size, len(PAYLOAD))
        self.assertEqual([p.name for p in list_files(self.tmp)], [path.name])

    def test_fetch_file_and_resume(self):
        part = self.tmp / "file.zip.part"
        part.write_bytes(PAYLOAD[:50_000])
        path = fetch_file(self.base + "/file.zip", self.tmp)
        self.assertEqual(path.read_bytes(), PAYLOAD)
        self.assertFalse(part.exists())

    def test_clean_partials(self):
        (self.tmp / "a.mp4.part").write_text("x")
        (self.tmp / "b.ytdl").write_text("x")
        (self.tmp / "keep.mp4").write_text("x")
        clean_partials(self.tmp)
        self.assertEqual(sorted(p.name for p in self.tmp.iterdir()), ["keep.mp4"])


class TestLimits(Base):
    def test_total_limit(self):
        t = time.time()
        with self.assertRaises(LimitError) as cm:
            download(self.base + "/drip.mp4", fmt_for_height(720), self.tmp,
                     Limits(max_total=3), quiet=True)
        self.assertEqual(cm.exception.kind, "total")
        self.assertLess(time.time() - t, 15)
        self.assertEqual(list(self.tmp.iterdir()), [])   # partials cleaned

    def test_stall_limit(self):
        t = time.time()
        with self.assertRaises(LimitError) as cm:
            download(self.base + "/hang.mp4", fmt_for_height(720), self.tmp,
                     Limits(stall=3), quiet=True)
        self.assertEqual(cm.exception.kind, "stall")
        self.assertLess(time.time() - t, 25)
        self.assertEqual(list(self.tmp.iterdir()), [])

    def test_size_limit(self):
        with self.assertRaises(LimitError) as cm:
            download(self.base + "/big.mp4", fmt_for_height(720), self.tmp,
                     Limits(max_size=10 * 1024**2), quiet=True)
        self.assertEqual(cm.exception.kind, "size")
        self.assertEqual(list(self.tmp.iterdir()), [])

    def test_cancel(self):
        ev = threading.Event()
        threading.Timer(1.5, ev.set).start()
        with self.assertRaises(LimitError) as cm:
            download(self.base + "/drip.mp4", fmt_for_height(720), self.tmp, quiet=True, cancel=ev)
        self.assertEqual(cm.exception.kind, "cancelled")

    def test_fetch_stall(self):
        with self.assertRaises(LimitError) as cm:
            fetch_file(self.base + "/hang.mp4", self.tmp, Limits(stall=3))
        self.assertEqual(cm.exception.kind, "stall")


if __name__ == "__main__":
    unittest.main()


class TestEnv(unittest.TestCase):
    def test_js_runtime_detection(self):
        import shutil
        from unittest import mock
        from snagbox import core
        with mock.patch.object(shutil, "which", side_effect=lambda n: "/x/node" if n == "node" else None):
            self.assertEqual(core.js_runtimes(), {"node": {"path": "/x/node"}})
        with mock.patch.object(shutil, "which", return_value=None):
            self.assertIsNone(core.js_runtimes())

    def test_cookies_missing_file(self):
        from snagbox import core
        with self.assertRaises(FileNotFoundError):
            core.ydl_base_opts("/nope/cookies.txt")

    def test_error_classification(self):
        from snagbox import core
        n = core._classify(Exception("Failed to resolve 'www.youtube.com' ([Errno 7] No address associated with hostname)"), core.Limits())
        self.assertIsInstance(n, core.NetworkError)
        b = core._classify(Exception("Sign in to confirm you’re not a bot"), core.Limits())
        self.assertIsInstance(b, core.BlockedError)


class TestCodecSort(unittest.TestCase):
    """At 480p the default pick is AV1+Opus; compat mode must pick H.264+AAC."""

    def test_compat_prefers_h264(self):
        import copy
        import yt_dlp

        def f(i, h, v, a, ext, tbr):
            d = dict(format_id=i, ext=ext, vcodec=v, acodec=a, tbr=tbr, protocol="https", url="http://x/" + i)
            if h:
                d.update(height=h, width=int(h * 16 / 9))
            return d

        info = {"id": "t", "title": "t", "extractor": "test", "webpage_url": "http://x/", "formats": [
            f("397", 480, "av01.0.04M.08", "none", "mp4", 230),
            f("244", 480, "vp9", "none", "webm", 304),
            f("135", 480, "avc1.4D401E", "none", "mp4", 238),
            f("140", 0, "none", "mp4a.40.2", "m4a", 129),
            f("251", 0, "none", "opus", "webm", 147),
        ]}

        def pick(sort):
            o = {"format": fmt_for_height(480), "quiet": True, "no_warnings": True}
            if sort:
                o["format_sort"] = sort
            with yt_dlp.YoutubeDL(o) as y:
                return y.process_ie_result(copy.deepcopy(info), download=False)["format_id"]

        self.assertEqual(pick(None), "397+251")
        self.assertEqual(pick(["res", "vcodec:h264", "acodec:aac"]), "135+140")


class TestGeoAndProxy(unittest.TestCase):
    def test_geoblock_classification(self):
        from snagbox import core
        g1 = core._classify(
            Exception("ERROR: [SomeSite] abc123: Redirection detected; the video may be deleted or require login"),
            core.Limits(),
        )
        self.assertIsInstance(g1, core.GeoBlockedError)
        self.assertIsInstance(g1, core.BlockedError)
        self.assertIn("cookies", core.limit_message(g1).lower())

        g2 = core._classify(Exception("To watch this video, you must verify your age"), core.Limits())
        self.assertIsInstance(g2, core.GeoBlockedError)

    def test_proxy_resolution_and_redaction(self):
        from unittest import mock
        from snagbox import core
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": td, "SNAGBOX_PROXY": "socks5://u:secret@1.2.3.4:1080"}, clear=False):
                self.assertEqual(core.proxy_url(), "socks5://u:secret@1.2.3.4:1080")
                self.assertEqual(core.redact_proxy(core.proxy_url()), "socks5://***@1.2.3.4:1080")
                opts = core.ydl_base_opts()
                self.assertEqual(opts["proxy"], "socks5://u:secret@1.2.3.4:1080")
                # Explicit proxy overrides env
                opts2 = core.ydl_base_opts(proxy="http://5.6.7.8:8080")
                self.assertEqual(opts2["proxy"], "http://5.6.7.8:8080")

    def test_probe_rejects_storyboard_only_formats(self):
        from unittest import mock
        from yt_dlp.utils import DownloadError
        from snagbox import core

        fake_info = {
            "id": "xhhNggD",
            "title": "Blocked page",
            "formats": [
                {"format_id": "sb0", "ext": "mhtml", "vcodec": "none", "acodec": "none", "url": "http://x/sb.mhtml"},
            ],
        }
        with mock.patch.object(__import__("yt_dlp").YoutubeDL, "extract_info", return_value=fake_info):
            with self.assertRaises(DownloadError) as cm:
                core.probe("https://example.com/video")
            self.assertIn("No playable video formats found", str(cm.exception))
