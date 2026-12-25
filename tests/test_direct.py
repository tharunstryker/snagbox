import asyncio
import sys
import tempfile
import threading
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from snagbox.bot.config import BotConfig
from snagbox.core import LimitError, Limits, drive_download_url, fetch_gdrive
from snagbox.bot.logic import Session, direct_file_name, drive_link, quality_rows
from snagbox.bot.runner import JobRunner, Stats


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


class IO:
    def __init__(self):
        self.sent, self.texts = None, []

    async def edit(self, text, rows=None):
        self.texts.append(text)

    async def send(self, path, kind, caption, name, meta, progress, should_stop):
        self.sent = (kind, name, path.read_bytes())

    async def close(self):
        pass


class TestDirect(unittest.TestCase):
    def test_detect(self):
        self.assertEqual(direct_file_name("https://a.com/x/My%20App.APK?t=1"), "My App.APK")
        self.assertIsNone(direct_file_name("https://youtube.com/watch?v=abc"))
        self.assertIsNone(direct_file_name("https://a.com/page.html"))
        self.assertEqual(quality_rows("t", {"direct": True})[0][0][1], "q:t:file")

    def test_download_and_send(self):
        with tempfile.TemporaryDirectory() as src, tempfile.TemporaryDirectory() as out:
            Path(src, "a.zip").write_bytes(b"hello")
            srv = ThreadingHTTPServer(("127.0.0.1", 0), partial(Quiet, directory=src))
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            try:
                cfg = BotConfig("t", 1, "h", {1}, dir=Path(out))
                sess = Session("tok", f"http://127.0.0.1:{srv.server_port}/a.zip",
                               {"title": "a.zip", "direct": True}, 1)
                io = IO()
                asyncio.run(JobRunner(cfg, Stats()).run(io, sess, "file"))
            finally:
                srv.shutdown()
                srv.server_close()
            self.assertEqual(io.sent, ("document", "a.zip", b"hello"), io.texts)


def fake(code):
    return [sys.executable, "-c", "import sys, time, pathlib; out = pathlib.Path(sys.argv[2]); " + code]


class TestDrive(unittest.TestCase):
    def test_detect(self):
        self.assertEqual(drive_link("https://drive.google.com/file/d/abc/view"), "file")
        self.assertEqual(drive_link("https://drive.google.com/open?id=abc"), "file")
        self.assertEqual(drive_link("https://drive.google.com/drive/folders/abc"), "folder")
        self.assertIsNone(drive_link("https://example.com/file/d/abc"))

    def run_fake(self, code, **kw):
        with tempfile.TemporaryDirectory() as d:
            path = fetch_gdrive("u", Path(d), command=fake(code), **kw)
            return path.name, path.read_bytes()

    def test_success(self):
        self.assertEqual(self.run_fake("(out / 'a.bin').write_bytes(b'ok')"), ("a.bin", b"ok"))

    def test_refused(self):
        with self.assertRaises(Exception) as c:
            self.run_fake("sys.exit(1)")
        self.assertIn("Anyone with the link", str(c.exception))

    def test_cancel_stops_process(self):
        stop = threading.Event()
        stop.set()
        with self.assertRaises(LimitError) as c:
            self.run_fake("time.sleep(30)", cancel=stop)
        self.assertEqual(c.exception.kind, "cancelled")

    def test_too_big(self):
        with self.assertRaises(LimitError) as c:
            self.run_fake("(out / 'a').write_bytes(b'x' * 100)", limits=Limits(max_size=10))
        self.assertEqual(c.exception.kind, "size")


class FrozenIO(IO):
    """An upload that hangs and never reports progress."""
    def __init__(self, job_cancel):
        super().__init__()
        self.job_cancel = job_cancel

    async def send(self, *a):
        asyncio.get_running_loop().call_later(0.2, self.job_cancel)
        await asyncio.sleep(60)


class TestFrozenUpload(unittest.TestCase):
    def test_cancel(self):
        with tempfile.TemporaryDirectory() as src, tempfile.TemporaryDirectory() as out:
            Path(src, "a.zip").write_bytes(b"hello")
            srv = ThreadingHTTPServer(("127.0.0.1", 0), partial(Quiet, directory=src))
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            try:
                runner = JobRunner(BotConfig("t", 1, "h", {1}, dir=Path(out)), Stats())
                sess = Session("tok", f"http://127.0.0.1:{srv.server_port}/a.zip",
                               {"title": "a.zip", "direct": True}, 1)
                io = FrozenIO(lambda: runner.cancel_token("tok"))
                asyncio.run(asyncio.wait_for(runner.run(io, sess, "file"), 10))
            finally:
                srv.shutdown()
                srv.server_close()
            self.assertIn("Cancelled", io.texts[-1])
            self.assertEqual(runner.pending, 0)


class TestDriveUrl(unittest.TestCase):
    def test_share_link(self):
        self.assertEqual(drive_download_url("https://drive.google.com/file/d/a-B_1/view?usp=drivesdk"),
                         "https://drive.google.com/uc?id=a-B_1")

    def test_reason_is_shown(self):
        with tempfile.TemporaryDirectory() as d, self.assertRaises(Exception) as c:
            fetch_gdrive("u", Path(d), command=fake("print('REASON: quota exceeded'); sys.exit(1)"))
        self.assertIn("quota exceeded", str(c.exception))
