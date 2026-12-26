import asyncio
import tempfile
import threading
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from snagbox.bot.config import BotConfig
from snagbox.bot.logic import Session, direct_file_name, quality_rows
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
